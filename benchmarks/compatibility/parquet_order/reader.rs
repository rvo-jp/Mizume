#[cfg(not(feature = "modern"))]
use parquet_legacy as parquet;
#[cfg(feature = "modern")]
use parquet_modern as parquet;

use parquet::{
    column::reader::ColumnReader,
    data_type::Int96,
    file::{
        page_index::column_index::ColumnIndexMetaData,
        reader::{FileReader, SerializedFileReader},
        serialized_reader::ReadOptionsBuilder,
    },
};
use std::{error::Error, fs::File};

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn timestamp(value: &Int96) -> String {
    value
        .data()
        .iter()
        .map(|word| hex(&word.to_le_bytes()))
        .collect()
}

fn double(value: &f64) -> String {
    hex(&value.to_le_bytes())
}

fn observe(file: &str, rows_only: bool) -> Result<(), Box<dyn Error>> {
    let options = ReadOptionsBuilder::new();
    let options = if rows_only {
        options
    } else {
        options.with_page_index()
    };
    let reader = SerializedFileReader::new_with_options(File::open(file)?, options.build())?;
    let metadata = reader.metadata();
    if metadata.num_row_groups() != 1 || metadata.row_group(0).num_columns() != 1 {
        return Err("expected one column and one row group".into());
    }
    let group = reader.get_row_group(0)?;
    if rows_only {
        let rows = usize::try_from(group.metadata().num_rows())?;
        match group.get_column_reader(0)? {
            ColumnReader::Int96ColumnReader(mut reader) => {
                let mut values = Vec::new();
                let mut levels = Vec::new();
                let (records, count, _) =
                    reader.read_records(rows, Some(&mut levels), None, &mut values)?;
                if records != rows || count != rows || values.len() != rows {
                    return Err("expected non-null INT96 rows".into());
                }
                for value in &values {
                    println!("row {}", timestamp(value));
                }
            }
            ColumnReader::DoubleColumnReader(mut reader) => {
                let mut values = Vec::new();
                let mut levels = Vec::new();
                let (records, count, _) =
                    reader.read_records(rows, Some(&mut levels), None, &mut values)?;
                if records != rows || count != rows || values.len() != rows {
                    return Err("expected non-null DOUBLE rows".into());
                }
                for value in &values {
                    println!("row {}", double(value));
                }
            }
            _ => return Err("expected INT96 or DOUBLE".into()),
        }
        return Ok(());
    }
    let order = metadata.file_metadata().column_order(0);
    println!("order {order:?}");
    if let Some(statistics) = group.metadata().column(0).statistics() {
        if let (Some(min), Some(max)) = (statistics.min_bytes_opt(), statistics.max_bytes_opt()) {
            println!("group {} {}", hex(min), hex(max));
        }
    }
    #[cfg(not(feature = "modern"))]
    let index = metadata.column_index().map(|index| &index[0][0]);
    #[cfg(feature = "modern")]
    let index = metadata
        .page_index()
        .and_then(|index| index.column_index(0, 0));
    match index {
        Some(ColumnIndexMetaData::INT96(index)) => {
            for (min, max) in index.min_values_iter().zip(index.max_values_iter()) {
                if let (Some(min), Some(max)) = (min, max) {
                    println!("page {} {}", timestamp(min), timestamp(max));
                }
            }
        }
        Some(ColumnIndexMetaData::DOUBLE(index)) => {
            for (min, max) in index.min_values_iter().zip(index.max_values_iter()) {
                if let (Some(min), Some(max)) = (min, max) {
                    println!("page {} {}", double(min), double(max));
                }
            }
        }
        _ => {}
    }
    Ok(())
}

fn main() {
    let mut arguments = std::env::args().skip(1);
    let rows_only = match arguments.next().as_deref() {
        Some("rows") => true,
        Some("metadata") => false,
        _ => std::process::exit(2),
    };
    let path = arguments.next().expect("provide a Parquet path");
    match observe(&path, rows_only) {
        Ok(()) => {}
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
