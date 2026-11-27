#[cfg(not(feature = "modern"))]
use parquet_legacy as parquet;
#[cfg(feature = "modern")]
use parquet_modern as parquet;

use parquet::{
    basic::ColumnOrder,
    column::reader::{ColumnReader, ColumnReaderImpl},
    data_type::{DataType, Int96},
    file::{
        reader::{FileReader, SerializedFileReader},
        statistics::Statistics,
    },
};
use std::{error::Error, fs::File, path::Path};

type Timestamp = (i32, i64);
#[derive(Clone, Copy, PartialEq)]
enum Strategy {
    Full,
    Ordered,
    Unchecked,
    WrongRow,
}

#[derive(Clone, Copy)]
enum Comparison {
    Equal,
    Less,
    AtLeast,
}

impl Comparison {
    fn matches<T: PartialOrd>(self, row: T, value: T) -> bool {
        match self {
            Self::Equal => row == value,
            Self::Less => row < value,
            Self::AtLeast => row >= value,
        }
    }

    fn possible<T: PartialOrd>(self, min: Option<T>, max: Option<T>, value: T) -> bool {
        match self {
            Self::Equal => min.is_none_or(|min| min <= value) && max.is_none_or(|max| value <= max),
            Self::Less => min.is_none_or(|min| min < value),
            Self::AtLeast => max.is_none_or(|max| value <= max),
        }
    }
}

fn timestamp(value: &Int96) -> Timestamp {
    let [low, high, day] = value.data() else {
        unreachable!("an INT96 has three 32-bit words");
    };
    (
        *day as i32,
        (u64::from(*high) << 32 | u64::from(*low)) as i64,
    )
}

fn encoded(value: Timestamp) -> [u8; 12] {
    let mut bytes = [0; 12];
    bytes[..8].copy_from_slice(&value.1.to_le_bytes());
    bytes[8..].copy_from_slice(&value.0.to_le_bytes());
    bytes
}

fn chronological(order: ColumnOrder) -> bool {
    #[cfg(feature = "modern")]
    {
        order == ColumnOrder::INT96_TIMESTAMP_ORDER
    }
    #[cfg(not(feature = "modern"))]
    {
        let _ = order;
        false
    }
}

fn timestamp_possible(
    strategy: Strategy,
    order: ColumnOrder,
    statistics: Option<&Statistics>,
    cmp: Comparison,
    value: Timestamp,
) -> bool {
    let Some(Statistics::Int96(bounds)) = statistics else {
        return true;
    };
    let (Some(lower), Some(upper)) = (bounds.min_opt(), bounds.max_opt()) else {
        return true;
    };
    match strategy {
        Strategy::Ordered if chronological(order) => {
            cmp.possible(Some(timestamp(lower)), Some(timestamp(upper)), value)
        }
        Strategy::Unchecked => cmp.possible(
            Some(encoded(timestamp(lower))),
            Some(encoded(timestamp(upper))),
            encoded(value),
        ),
        _ => true,
    }
}

fn decimal_possible(
    strategy: Strategy,
    statistics: Option<&Statistics>,
    cmp: Comparison,
    value: f64,
) -> bool {
    let Some(Statistics::Double(bounds)) = statistics else {
        return true;
    };
    if matches!(strategy, Strategy::Full | Strategy::WrongRow) {
        return true;
    }
    let usable = |bound: &&f64| strategy == Strategy::Unchecked || !bound.is_nan();
    cmp.possible(
        bounds.min_opt().filter(usable).copied(),
        bounds.max_opt().filter(usable).copied(),
        value,
    )
}

fn matching_rows<T: DataType>(
    mut reader: ColumnReaderImpl<T>,
    rows: usize,
    matches: impl Fn(&T::T) -> bool,
) -> Result<u32, Box<dyn Error>> {
    let mut values = Vec::new();
    let mut levels = Vec::new();
    let (records, count, _) = reader.read_records(rows, Some(&mut levels), None, &mut values)?;
    if records != rows || count != rows || values.len() != rows {
        return Err("expected one decoded value per row".into());
    }
    Ok(values
        .iter()
        .enumerate()
        .filter(|(_, row)| matches(row))
        .fold(0, |mask, (index, _)| mask | 1 << index))
}

fn query(
    strategy: Strategy,
    file: usize,
    operation: i32,
    day: i32,
    bits: u64,
) -> Result<i32, Box<dyn Error>> {
    let fixture = [
        "int96.parquet",
        "legacy_int96.parquet",
        "legacy_nan.parquet",
    ]
    .get(file)
    .ok_or("unknown fixture")?;
    let cmp = match operation {
        0 | 3 => Comparison::Equal,
        1 => Comparison::Less,
        2 => Comparison::AtLeast,
        _ => return Err("unknown query operation".into()),
    };
    let path = Path::new(env!("MIZUME_PARQUET_FIXTURES")).join(fixture);
    let reader = SerializedFileReader::new(File::open(path)?)?;
    let metadata = reader.metadata();
    if metadata.num_row_groups() != 1 || metadata.row_group(0).num_columns() != 1 {
        return Err("expected one row group and one column".into());
    }
    let group = metadata.row_group(0);
    let stats = group.column(0).statistics();
    let rows = usize::try_from(group.num_rows())?;
    if rows > 30 {
        return Err("row identity bitset holds at most 30 rows".into());
    }
    let matches = if file == 2 {
        let value = f64::from_bits(bits);
        if operation != 3 && !decimal_possible(strategy, stats, cmp, value) {
            return Ok(0);
        }
        let ColumnReader::DoubleColumnReader(column) =
            reader.get_row_group(0)?.get_column_reader(0)?
        else {
            return Err("expected a DOUBLE column".into());
        };
        matching_rows(column, rows, |row| {
            if operation == 3 {
                row.is_nan()
            } else {
                cmp.matches(*row, value)
            }
        })?
    } else {
        if operation == 3 {
            return Err("NaN requires a DOUBLE column".into());
        }
        let value = (day, bits as i64);
        if !timestamp_possible(
            strategy,
            metadata.file_metadata().column_order(0),
            stats,
            cmp,
            value,
        ) {
            return Ok(0);
        }
        let ColumnReader::Int96ColumnReader(column) =
            reader.get_row_group(0)?.get_column_reader(0)?
        else {
            return Err("expected an INT96 column".into());
        };
        matching_rows(column, rows, |row| cmp.matches(timestamp(row), value))?
    };
    let matches = if strategy == Strategy::WrongRow && rows > 1 {
        ((matches << 1) | (matches >> (rows - 1))) & ((1 << rows) - 1)
    } else {
        matches
    };
    // Bit zero marks the read. The remaining bits identify the individual matching rows.
    Ok(i32::try_from(matches * 2 + 1)?)
}

#[unsafe(no_mangle)]
pub extern "C" fn run_parquet_query(
    strategy: i32,
    file: i32,
    operation: i32,
    day: i32,
    low: i32,
    high: i32,
) -> i32 {
    let strategy = match strategy {
        0 => Strategy::Full,
        1 => Strategy::Ordered,
        2 => Strategy::Unchecked,
        3 => Strategy::WrongRow,
        _ => return -1,
    };
    let bits = (u64::from(high as u32) << 32) | u64::from(low as u32);
    query(strategy, file as usize, operation, day, bits).unwrap_or(-1)
}
