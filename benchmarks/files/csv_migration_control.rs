use std::io::{self, Write};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().collect();
    let delimiter = args[1].as_bytes()[0];
    let mut reader = csv::ReaderBuilder::new()
        .delimiter(delimiter)
        .has_headers(false)
        .flexible(true)
        .buffer_capacity(32 * 1024)
        .from_reader(io::stdin().lock());
    let mut output = io::BufWriter::new(io::stdout().lock());
    if args[2] == "write" {
        let mut writer = csv::WriterBuilder::new()
            .delimiter(b';')
            .quote_style(csv::QuoteStyle::Always)
            .flexible(true)
            .buffer_capacity(32 * 1024)
            .from_writer(output);
        for record in reader.byte_records() {
            writer.write_byte_record(&record?)?;
        }
        writer.flush()?;
    } else {
        for record in reader.byte_records() {
            let record = record?;
            for (index, field) in record.iter().enumerate() {
                output.write_all(field)?;
                output.write_all(&[if index + 1 == record.len() { 255 } else { 254 }])?;
            }
        }
        output.flush()?;
    }
    Ok(())
}
