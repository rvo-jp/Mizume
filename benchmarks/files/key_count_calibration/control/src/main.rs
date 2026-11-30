use std::collections::HashMap;
use std::error::Error;
use std::io::{self, Write};
use std::path::Path;

const MAX_KEYS: usize = 8192;
const MAX_KEY_BYTES: usize = 256 * 1024;
const MAX_OUTPUT: usize = 1024 * 1024;

fn count(path: &Path, column: &str) -> Result<Vec<u8>, Box<dyn Error>> {
    if path.metadata()?.len() > 1024 * 1024 * 1024 {
        return Err("input exceeds the byte budget".into());
    }
    let mut reader = csv::ReaderBuilder::new().from_path(path)?;
    let mut matching_columns = reader
        .byte_headers()?
        .iter()
        .enumerate()
        .filter_map(|(position, bytes)| (bytes == column.as_bytes()).then_some(position));
    let index = matching_columns.next().ok_or("missing column")?;
    if matching_columns.next().is_some() {
        return Err("duplicate column".into());
    }
    let mut groups: HashMap<Vec<u8>, u64> = HashMap::with_capacity(MAX_KEYS);
    let mut key_bytes = 0;
    let mut record = csv::ByteRecord::new();
    while reader.read_byte_record(&mut record)? {
        if !record.as_slice().is_ascii()
            && record.iter().any(|field| str::from_utf8(field).is_err())
        {
            return Err("invalid UTF-8".into());
        }
        let key = record.get(index).ok_or("missing key")?;
        if let Some(count) = groups.get_mut(key) {
            *count = count.checked_add(1).ok_or("count overflow")?;
            continue;
        }
        let encoded_size = key.len() + key.iter().filter(|byte| **byte == b'"').count();
        if groups.len() == MAX_KEYS || encoded_size > MAX_KEY_BYTES - key_bytes {
            return Err("key capacity exceeded".into());
        }
        if key.iter().any(|byte| matches!(byte, b'\t' | b'\r' | b'\n')) {
            return Err("ambiguous field separator".into());
        }
        groups.insert(key.to_vec(), 1);
        key_bytes += encoded_size;
    }
    let mut ordered: Vec<_> = groups.into_iter().collect();
    ordered.sort_unstable_by(|left, right| left.0.cmp(&right.0));
    let mut result = Vec::new();
    for (key, count) in ordered {
        for byte in key {
            if byte == b'"' {
                result.push(b'"');
            }
            result.push(byte);
        }
        writeln!(result, "\t{count}")?;
        if result.len() > MAX_OUTPUT {
            return Err("output capacity exceeded".into());
        }
    }
    Ok(result)
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args().skip(1);
    let path = args.next().ok_or("supply the input path")?;
    let column = args.next().ok_or("supply the key column")?;
    io::stdout()
        .lock()
        .write_all(&count(Path::new(&path), &column)?)?;
    Ok(())
}
