use std::error::Error;
use std::io::{self, Cursor, Read, Write};

use binrw::{BinRead, BinWrite};

const PCM_GUID: [u8; 16] = [1, 0, 0, 0, 0, 0, 16, 0, 128, 0, 0, 170, 0, 56, 155, 113];

#[binrw::binrw]
#[brw(little)]
struct PcmFormat {
    encoding: u16,
    channels: u16,
    rate: u32,
    byte_rate: u32,
    align: u16,
    bits: u16,
}

#[binrw::binrw]
#[brw(little)]
struct ExtensiblePcm {
    common: PcmFormat,
    extension_size: u16,
    valid_bits: u16,
    mask: u32,
    subtype: [u8; 16],
}

#[derive(Clone, Copy)]
#[repr(u32)]
enum Speakers {
    Rear = 0x3f,
    Side = 0x60f,
}

impl Speakers {
    const ALL: [Self; 2] = [Self::Rear, Self::Side];

    fn label(self) -> &'static str {
        match self {
            Self::Rear => "rear",
            Self::Side => "side",
        }
    }

    fn from_wire(channels: u16, mask: u32) -> Option<Self> {
        if channels == 6 {
            Self::ALL.into_iter().find(|layout| *layout as u32 == mask)
        } else {
            None
        }
    }
}

fn encode(name: &str, channels: u16, rate: u32, bits: u16) -> Result<Vec<u8>, Box<dyn Error>> {
    let speakers = Speakers::ALL
        .into_iter()
        .find(|layout| layout.label() == name);
    let encoding = match (name, channels, speakers) {
        ("pcm", 1 | 2, None) => 1,
        (_, 6, Some(_)) => 0xfffe,
        _ => return Err("unsupported channel count or layout".into()),
    };
    if ![8, 16, 24, 32].contains(&bits) || rate == 0 {
        return Err("unsupported PCM width or rate".into());
    }
    let align = channels * (bits / 8);
    let byte_rate = rate
        .checked_mul(u32::from(align))
        .ok_or("byte rate overflow")?;
    let common = PcmFormat {
        encoding,
        channels,
        rate,
        byte_rate,
        align,
        bits,
    };
    let mut bytes = Cursor::new(Vec::new());
    if let Some(speakers) = speakers {
        let extensible = ExtensiblePcm {
            common,
            extension_size: 22,
            valid_bits: bits,
            mask: speakers as u32,
            subtype: PCM_GUID,
        };
        extensible.write(&mut bytes)?;
    } else {
        common.write(&mut bytes)?;
    }
    Ok(bytes.into_inner())
}

fn decode(bytes: &[u8]) -> Result<&'static str, Box<dyn Error>> {
    let mut input = Cursor::new(bytes);
    let common = PcmFormat::read(&mut input)?;
    let align = u32::from(common.channels) * u32::from(common.bits / 8);
    if common.channels == 0
        || common.rate == 0
        || ![8, 16, 24, 32].contains(&common.bits)
        || u32::from(common.align) != align
        || common.rate.checked_mul(align) != Some(common.byte_rate)
    {
        return Err("invalid PCM geometry".into());
    }
    match common.encoding {
        1 => Ok("unspecified"),
        0xfffe => {
            input.set_position(0);
            let extension = ExtensiblePcm::read(&mut input)?;
            if !(22..=bytes.len() - 18).contains(&usize::from(extension.extension_size))
                || extension.valid_bits != common.bits
                || extension.subtype != PCM_GUID
            {
                return Err("invalid PCM extension".into());
            }
            Ok(Speakers::from_wire(common.channels, extension.mask)
                .map_or("unspecified", Speakers::label))
        }
        _ => Err("unsupported PCM".into()),
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [command, name, channels, rate, bits] if command == "encode" => {
            let bytes = encode(name, channels.parse()?, rate.parse()?, bits.parse()?)?;
            io::stdout().write_all(&bytes)?;
        }
        [command] if command == "decode" => {
            let mut bytes = Vec::new();
            io::stdin().read_to_end(&mut bytes)?;
            println!("{}", decode(&bytes)?);
        }
        _ => return Err("expected encode LAYOUT CHANNELS RATE BITS or decode".into()),
    }
    Ok(())
}
