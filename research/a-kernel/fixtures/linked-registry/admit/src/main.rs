use object::{Architecture, BinaryFormat, Object, ObjectSection, SectionKind};
use std::error::Error;
use std::path::PathBuf;

const HEADER: u32 = u32::from_le_bytes(*b"MRAS");

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args_os().skip(1);
    let (Some(path), Some(policy), None) = (args.next(), args.next(), args.next()) else {
        return Err("usage: admit ARTIFACT REQUIRED-STAGES".into());
    };
    let path = PathBuf::from(path);
    let requirements = std::fs::read_to_string(policy)?;
    let mut required: Vec<(u32, u32)> = requirements
        .split_whitespace()
        .map(|row| {
            let (id, version) = row.split_once('/').ok_or("expected ID/VERSION")?;
            Ok::<_, Box<dyn Error>>((id.parse()?, version.parse()?))
        })
        .collect::<Result<_, _>>()?;
    required.sort_unstable();
    if required.iter().any(|&(id, _)| id == HEADER)
        || required.windows(2).any(|rows| rows[0].0 == rows[1].0)
    {
        return Err("expected distinct required stage IDs".into());
    }

    let data = std::fs::read(&path)?;
    let binary = object::File::parse(data.as_slice())?;
    let stages = linked_stages(&binary)?;
    if stages != required {
        return Err(format!(
            "{}: required {required:?}, linked {stages:?}",
            path.display()
        )
        .into());
    }
    println!("{}: admitted {stages:?}", path.display());
    Ok(())
}

fn linked_stages(binary: &object::File<'_>) -> Result<Vec<(u32, u32)>, Box<dyn Error>> {
    if !binary.is_64()
        || !binary.is_little_endian()
        || binary.entry() == 0
        || !matches!(
            (binary.format(), binary.architecture()),
            (
                BinaryFormat::MachO,
                Architecture::Aarch64 | Architecture::X86_64
            ) | (BinaryFormat::Elf, Architecture::X86_64)
        )
    {
        return Err("expected a supported linked 64-bit little-endian executable".into());
    }

    let mut stages = None;
    for section in binary
        .sections()
        .filter(|section| section.kind() == SectionKind::Data)
    {
        let data = section.data()?;
        let (records, trailing) = data.as_chunks::<16>();
        let fields = records.iter().map(|record| {
            (
                u32::from_le_bytes([record[0], record[1], record[2], record[3]]),
                u32::from_le_bytes([record[4], record[5], record[6], record[7]]),
            )
        });
        let mut headers = fields.clone().filter(|&(id, _)| id == HEADER);
        let Some((_, version)) = headers.next() else {
            continue;
        };
        if stages.is_some() || headers.next().is_some() {
            return Err("multiple registry headers".into());
        }
        if !trailing.is_empty() || version != 1 {
            return Err("unsupported registry record layout".into());
        }
        stages = Some(fields.filter(|&(id, _)| id != HEADER).collect::<Vec<_>>());
    }

    let mut stages = stages.ok_or("registry header is missing")?;
    stages.sort_unstable();
    Ok(stages)
}
