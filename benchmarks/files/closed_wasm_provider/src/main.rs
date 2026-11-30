//! Run a byte-only external decoder with no imports or shared host memory.
use std::{
    env,
    error::Error,
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{FileExt, OpenOptionsExt},
    path::Path,
};
use wasmi::{Config, Engine, Instance, Module, Store, StoreLimits, StoreLimitsBuilder};

const MODULE_BYTES: usize = 64 * 1024;
const MEMORY_BYTES: usize = 640 * 1024;
const BUFFER_BYTES: usize = 128 * 1024;
const TILE_BYTES: usize = 2 * 1024 * 1024;
const FUEL: u64 = 6_000_000;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

enum Call {
    Decode(usize),
    Header,
    Locate(u64),
}

struct Decoder {
    engine: Engine,
    module: Module,
}

impl Decoder {
    fn build(bytes: &[u8]) -> Result<Self> {
        let mut config = Config::default();
        config
            .consume_fuel(true)
            .allow_start_fn(false)
            .set_min_stack_height(1024)
            .set_max_stack_height(16384)
            .set_max_recursion_depth(128);
        let engine = Engine::new(&config);
        let module = Module::new(&engine, bytes)?;
        if module.imports().next().is_some() {
            return Err("provider has an import".into());
        }
        Ok(Self { engine, module })
    }

    fn run(&self, input: &[u8], call: Call, fuel: u64) -> Result<(i32, Vec<u8>, u64)> {
        if input.len() > BUFFER_BYTES {
            return Err("input exceeds the transfer limit".into());
        }
        let capacity = match call {
            Call::Decode(capacity) if capacity <= BUFFER_BYTES => capacity,
            Call::Decode(_) => return Err("output exceeds the transfer limit".into()),
            Call::Header => 48,
            Call::Locate(_) => 16,
        };
        let limits = StoreLimitsBuilder::new()
            .memory_size(MEMORY_BYTES)
            .memories(1)
            .instances(1)
            .tables(1)
            .table_elements(256)
            .build();
        let mut store = Store::new(&self.engine, limits);
        store.limiter(|limits: &mut StoreLimits| limits);
        store.set_fuel(fuel)?;
        let instance = Instance::new(&mut store, &self.module, &[])?;
        let memory = instance
            .get_memory(&store, "memory")
            .ok_or("missing memory")?;
        let memory_type = memory.ty(&store);
        if memory.data_size(&store) != MEMORY_BYTES
            || memory_type.maximum() != Some(memory_type.minimum())
        {
            return Err("provider does not have the fixed memory layout".into());
        }
        let address = instance.get_typed_func::<(), i32>(&store, "input_address")?;
        let address = usize::try_from(address.call(&mut store, ())?)?;
        memory.write(&mut store, address, input)?;
        let length = i32::try_from(input.len())?;
        let result = match call {
            Call::Decode(_) => instance
                .get_typed_func::<(i32, i32), i32>(&store, "decode")?
                .call(&mut store, (length, i32::try_from(capacity)?))?,
            Call::Header => instance
                .get_typed_func::<i32, i32>(&store, "header")?
                .call(&mut store, length)?,
            Call::Locate(tile) => instance
                .get_typed_func::<(i32, i64), i32>(&store, "locate")?
                .call(&mut store, (length, tile as i64))?,
        };
        if result != 0 && !(result == 1 && matches!(call, Call::Locate(_))) {
            return Err(format!("provider returned {result}").into());
        }
        let size = instance.get_typed_func::<(), i32>(&store, "output_length")?;
        let size = usize::try_from(size.call(&mut store, ())?)?;
        if size > capacity || (!matches!(call, Call::Decode(_)) && size != capacity) {
            return Err("invalid provider output size".into());
        }
        let address = instance.get_typed_func::<(), i32>(&store, "output_address")?;
        let address = usize::try_from(address.call(&mut store, ())?)?;
        let mut output = vec![0; size];
        memory.read(&store, address, &mut output)?;
        Ok((result, output, fuel - store.get_fuel()?))
    }
}

fn open_regular(path: impl AsRef<Path>) -> Result<(File, u64)> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err("use a regular file".into());
    }
    Ok((file, metadata.len()))
}

fn load_limited(path: impl AsRef<Path>, limit: usize) -> Result<Vec<u8>> {
    let (file, _) = open_regular(path)?;
    let mut bytes = Vec::new();
    file.take((limit as u64) + 1).read_to_end(&mut bytes)?;
    if bytes.len() > limit {
        return Err("file exceeds the limit".into());
    }
    Ok(bytes)
}

#[derive(Clone, Copy)]
struct Span {
    start: u64,
    size: u64,
}

impl Span {
    fn within(self, extent: u64) -> bool {
        self.start <= extent && self.size <= extent - self.start
    }

    fn child(self, relative: Self) -> Result<Self> {
        if !relative.within(self.size) {
            return Err("relative range leaves its section".into());
        }
        Ok(Self {
            start: self
                .start
                .checked_add(relative.start)
                .ok_or("range overflow")?,
            size: relative.size,
        })
    }
}

fn span(bytes: &[u8]) -> Span {
    Span {
        start: u64::from_le_bytes(bytes[..8].try_into().unwrap()),
        size: u64::from_le_bytes(bytes[8..16].try_into().unwrap()),
    }
}

fn read(file: &File, extent: u64, at: Span, maximum: usize) -> Result<Vec<u8>> {
    if !at.within(extent) || at.size > maximum as u64 {
        return Err("range leaves the input or exceeds its limit".into());
    }
    let mut data = vec![0; usize::try_from(at.size)?];
    file.read_exact_at(&mut data, at.start)?;
    Ok(data)
}

fn extract(path: &str, tile: u64, decoder: &Decoder, fuel: u64) -> Result<(Vec<u8>, u64)> {
    let (file, extent) = open_regular(path)?;
    let header = read(
        &file,
        extent,
        Span {
            start: 0,
            size: 127,
        },
        127,
    )?;
    let (_, sections, mut consumed) = decoder.run(&header, Call::Header, fuel)?;
    if sections[..16] != header[8..24] || sections[16..] != header[40..72] {
        return Err("provider changed the archive's declared sections".into());
    }
    let mut directory = span(&sections);
    let leaf = span(&sections[16..]);
    let tiles = span(&sections[32..]);
    if directory.start < 127
        || !directory.within(16384)
        || !leaf.within(extent)
        || !tiles.within(extent)
    {
        return Err("invalid archive sections".into());
    }
    for _ in 0..4 {
        let compressed = read(&file, extent, directory, BUFFER_BYTES)?;
        let (kind, window, used) = decoder.run(&compressed, Call::Locate(tile), fuel)?;
        consumed += used;
        if kind == 0 {
            return Ok((
                read(&file, extent, tiles.child(span(&window))?, TILE_BYTES)?,
                consumed,
            ));
        }
        directory = leaf.child(span(&window))?;
    }
    Err("directory depth exceeded".into())
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    let [module, mode, source, value, tail @ ..] = args.as_slice() else {
        return Err(
            "usage: closed-wasm-provider MODULE [decode|extract] INPUT CAPACITY_OR_TILE [FUEL]"
                .into(),
        );
    };
    let fuel = match tail {
        [] => FUEL,
        [fuel] => fuel.parse::<u64>()?,
        _ => return Err("invalid arguments".into()),
    };
    if fuel > FUEL {
        return Err("fuel exceeds the configured limit".into());
    }
    let decoder = Decoder::build(&load_limited(module, MODULE_BYTES)?)?;
    let (output, used) = match mode.as_str() {
        "decode" => {
            let input = load_limited(source, BUFFER_BYTES)?;
            let (_, output, used) = decoder.run(&input, Call::Decode(value.parse()?), fuel)?;
            (output, used)
        }
        "extract" => extract(source, value.parse()?, &decoder, fuel)?,
        _ => return Err("invalid operation".into()),
    };
    let mut out = io::stdout().lock();
    out.write_all(&output)?;
    out.flush()?;
    eprintln!("fuel={used}");
    Ok(())
}
