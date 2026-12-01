use std::error::Error;
use std::io::{self, Cursor, Read, Write};

use binrw::{BinRead, BinWrite};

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

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [command, tag, channels, rate, byte_rate, align, bits] if command == "encode" => {
            let pcm = PcmFormat {
                encoding: tag.parse()?,
                channels: channels.parse()?,
                rate: rate.parse()?,
                byte_rate: byte_rate.parse()?,
                align: align.parse()?,
                bits: bits.parse()?,
            };
            let mut bytes = Cursor::new([0; 16]);
            pcm.write(&mut bytes)?;
            io::stdout().write_all(&bytes.into_inner())?;
        }
        [command] if command == "decode" => {
            let mut input = io::stdin().lock();
            let mut bytes = [0; 16];
            input.read_exact(&mut bytes)?;
            if input.read(&mut [0])? != 0 {
                return Err("expected a fixed 16-byte fmt payload".into());
            }
            let pcm = PcmFormat::read(&mut Cursor::new(bytes))?;
            println!(
                "{} {} {} {} {} {}",
                pcm.encoding, pcm.channels, pcm.rate, pcm.byte_rate, pcm.align, pcm.bits,
            );
        }
        _ => return Err("expected encode TAG CHANNELS RATE BYTE_RATE ALIGN BITS or decode".into()),
    }
    Ok(())
}
