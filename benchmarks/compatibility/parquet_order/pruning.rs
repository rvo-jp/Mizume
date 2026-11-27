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
const TIMESTAMPS: [Timestamp; 6] = [
    (2440588, 86_399_999_999_999),
    (2440589, 0),
    (2440000, 123),
    (2440588, 1000),
    (2439999, 0),
    (2440590, 0),
];

#[derive(Clone, Copy, PartialEq)]
enum Strategy {
    Full,
    Ordered,
    Unchecked,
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
    value: Timestamp,
) -> bool {
    let Some(Statistics::Int96(bounds)) = statistics else {
        return true;
    };
    let (Some(lower), Some(upper)) = (bounds.min_opt(), bounds.max_opt()) else {
        return true;
    };
    match strategy {
        Strategy::Full => true,
        Strategy::Ordered if chronological(order) => {
            timestamp(lower) <= value && value <= timestamp(upper)
        }
        Strategy::Ordered => true,
        Strategy::Unchecked => {
            encoded(timestamp(lower)) <= encoded(value)
                && encoded(value) <= encoded(timestamp(upper))
        }
    }
}

fn decimal_possible(
    strategy: Strategy,
    statistics: Option<&Statistics>,
    value: Option<f64>,
) -> bool {
    let (Some(Statistics::Double(bounds)), Some(value)) = (statistics, value) else {
        return true;
    };
    let valid = |bound: &&f64| strategy == Strategy::Unchecked || !bound.is_nan();
    strategy == Strategy::Full
        || (bounds
            .min_opt()
            .filter(valid)
            .is_none_or(|min| *min <= value)
            && bounds
                .max_opt()
                .filter(valid)
                .is_none_or(|max| value <= *max))
}

fn count<T: DataType>(
    mut reader: ColumnReaderImpl<T>,
    rows: usize,
    matches: impl Fn(&T::T) -> bool,
) -> Result<i32, Box<dyn Error>> {
    let mut values = Vec::new();
    let mut levels = Vec::new();
    let (records, count, _) = reader.read_records(rows, Some(&mut levels), None, &mut values)?;
    if records != rows || count != rows || values.len() != rows {
        return Err("expected one decoded value per row".into());
    }
    Ok(i32::try_from(
        values.iter().filter(|value| matches(value)).count(),
    )?)
}

fn query(strategy: Strategy, case: usize, ordinal: usize) -> Result<i32, Box<dyn Error>> {
    let file = [
        "int96.parquet",
        "legacy_int96.parquet",
        "legacy_nan.parquet",
    ]
    .get(case)
    .ok_or("unknown fixture")?;
    let path = Path::new(env!("MIZUME_PARQUET_FIXTURES")).join(file);
    let reader = SerializedFileReader::new(File::open(path)?)?;
    let metadata = reader.metadata();
    if metadata.num_row_groups() != 1 || metadata.row_group(0).num_columns() != 1 {
        return Err("expected one row group and one column".into());
    }
    let group = metadata.row_group(0);
    let stats = group.column(0).statistics();
    let rows = usize::try_from(group.num_rows())?;
    let matches = if case == 2 {
        let &value = [Some(1.0), Some(0.5), Some(2.0), None]
            .get(ordinal)
            .ok_or("unknown decimal query")?;
        if !decimal_possible(strategy, stats, value) {
            return Ok(0);
        }
        let ColumnReader::DoubleColumnReader(column) =
            reader.get_row_group(0)?.get_column_reader(0)?
        else {
            return Err("expected a DOUBLE column".into());
        };
        count(column, rows, |row| {
            value.map_or_else(|| row.is_nan(), |value| *row == value)
        })?
    } else {
        let &value = TIMESTAMPS.get(ordinal).ok_or("unknown timestamp query")?;
        if !timestamp_possible(
            strategy,
            metadata.file_metadata().column_order(0),
            stats,
            value,
        ) {
            return Ok(0);
        }
        let ColumnReader::Int96ColumnReader(column) =
            reader.get_row_group(0)?.get_column_reader(0)?
        else {
            return Err("expected an INT96 column".into());
        };
        count(column, rows, |row| timestamp(row) == value)?
    };
    // Bit zero records an actual row-group read and the upper bits carry the result count.
    Ok(matches * 2 + 1)
}

#[unsafe(no_mangle)]
pub extern "C" fn run_parquet_query(strategy: i32, case: i32, ordinal: i32) -> i32 {
    let strategy = match strategy {
        0 => Strategy::Full,
        1 => Strategy::Ordered,
        2 => Strategy::Unchecked,
        _ => return -1,
    };
    query(strategy, case as usize, ordinal as usize).unwrap_or(-1)
}
