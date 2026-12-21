//! Independent bounded route-count and foreign-reference control.
use file_projection_rust::{CsvCursor, FileError, LineCursor, paths, prepare_output};
use memchr::memchr3;
use std::{collections::HashMap, io::{self, Write}, path::Path, os::unix::fs::MetadataExt, process::ExitCode};

const HELP: &str = "Usage: gtfs-route-stop-names-rust TRIPS STOPS STOP_TIMES ROUTE_ID OUTPUT\n";
const MAX_KEYS: usize = 262_144;
const MAX_KEY_BYTES: usize = 8 * 1024 * 1024;

struct Issue {
    table: &'static str,
    error: &'static str,
    record: Option<u64>,
    status: u8,
}

impl Issue {
    fn row(table: &'static str, record: u64, error: &'static str) -> Self {
        Self {
            table,
            error,
            record: Some(record),
            status: 65,
        }
    }

    fn file(table: &'static str, problem: FileError) -> Self {
        let (error, status) = problem.diagnostic();
        Self {
            table,
            error,
            record: None,
            status,
        }
    }
}

fn raw_value(row: &[u8], range: (usize, usize)) -> &[u8] {
    match &row[range.0..range.1] {
        [b'"', contents @ .., b'"'] => contents,
        contents => contents,
    }
}

fn fields<'a>(
    row: &'a [u8],
    terminated: bool,
    header: bool,
    mut field: impl FnMut(usize, &'a [u8]),
) -> Result<usize, &'static str> {
    let bytes = row.strip_suffix(b"\r").unwrap_or(row);
    if !terminated
        || memchr3(b'\t', b'\r', b'\n', bytes).is_some()
        || std::str::from_utf8(bytes).is_err()
    {
        return Err("invalid_csv");
    }
    let mut cursor = if header {
        CsvCursor::header()
    } else {
        CsvCursor::data()
    };
    let mut locate = |column, range| field(column, raw_value(bytes, range));
    cursor
        .find(bytes, &mut locate, || false)
        .map_err(|_| "invalid_csv")?;
    cursor
        .finish(bytes.len(), locate)
        .map_err(|_| "invalid_csv")?;
    Ok(cursor.column + 1)
}

fn open(
    path: &Path,
    table: &'static str,
    wants_route: bool,
    header_output: impl FnOnce(&[u8]) -> io::Result<()>,
) -> Result<(LineCursor, usize, usize, usize), Issue> {
    let mut lines = LineCursor::open(path).map_err(|error| Issue::file(table, error))?;
    let row = lines
        .next_row()
        .map_err(|error| Issue::file(table, error))?
        .ok_or(Issue {
            table,
            error: "missing_header",
            record: None,
            status: 65,
        })?;
    let (mut trip, mut route) = (None, None);
    let (mut repeated_trip, mut repeated_route) = (false, false);
    let width = fields(
        row.bytes,
        row.terminated,
        true,
        |column, value| match value {
            b"trip_id" => repeated_trip |= trip.replace(column).is_some(),
            b"route_id" => repeated_route |= route.replace(column).is_some(),
            _ => {}
        },
    )
    .map_err(|error| Issue::row(table, 1, error))?;
    if trip.is_none() || repeated_trip || (wants_route && (route.is_none() || repeated_route)) {
        return Err(Issue::row(table, 1, "invalid_header"));
    }
    header_output(row.bytes).map_err(|error| Issue::file(table, error.into()))?;
    Ok((lines, width, trip.unwrap(), route.unwrap_or(usize::MAX)))
}

fn route_matches(csv: &[u8], expected: &[u8]) -> bool {
    let mut remaining = csv.iter().copied();
    for &item in expected {
        if remaining.next() != Some(item) {
            return false;
        }
        if item == b'"' && remaining.next() != Some(item) {
            return false;
        }
    }
    remaining.next().is_none()
}

enum Index {
    Hash(HashMap<Box<[u8]>, bool>),
    Sorted(Vec<(Box<[u8]>, bool)>),
}

impl Index {
    fn find(&self, key: &[u8]) -> Option<bool> {
        match self {
            Self::Hash(index) => index.get(key).copied(),
            Self::Sorted(index) => index
                .binary_search_by(|(stored, _)| stored.as_ref().cmp(key))
                .ok()
                .map(|position| index[position].1),
        }
    }
}

fn build(path: &Path, route_filter: &[u8], sorted: bool) -> Result<Index, Issue> {
    const TABLE: &str = "trips";
    let (mut lines, width, trip_column, route_column) = open(path, TABLE, true, |_| Ok(()))?;
    let mut index = if sorted {
        Index::Sorted(Vec::new())
    } else {
        Index::Hash(HashMap::new())
    };
    let mut row_number = 1;
    let mut key_bytes = 0;
    let mut repeated = false;
    while let Some(row) = lines
        .next_row()
        .map_err(|error| Issue::file(TABLE, error))?
    {
        row_number += 1;
        let mut trip = &[][..];
        let mut assigned_route = &[][..];
        let actual = fields(row.bytes, row.terminated, false, |column, value| {
            if column == trip_column {
                trip = value;
            } else if column == route_column {
                assigned_route = value;
            }
        })
        .map_err(|error| Issue::row(TABLE, row_number, error))?;
        if actual != width {
            return Err(Issue::row(TABLE, row_number, "inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE, row_number, "empty_trip_id"));
        }
        if assigned_route.is_empty() {
            return Err(Issue::row(TABLE, row_number, "empty_route_id"));
        }
        key_bytes += trip.len();
        if row_number > (MAX_KEYS + 1) as u64 || key_bytes > MAX_KEY_BYTES {
            return Err(Issue::file(TABLE, FileError::Limit));
        }
        let selected = route_matches(assigned_route, route_filter);
        match &mut index {
            Index::Hash(map) => repeated |= map.insert(trip.into(), selected).is_some(),
            Index::Sorted(rows) => rows.push((trip.into(), selected)),
        }
    }
    if let Index::Sorted(rows) = &mut index {
        rows.sort_unstable_by(|(left, _), (right, _)| left.cmp(right));
        repeated = rows.windows(2).any(|pair| pair[0].0 == pair[1].0);
    }
    if repeated {
        return Err(Issue {
            table: TABLE,
            error: "duplicate_trip_id",
            record: None,
            status: 65,
        });
    }
    Ok(index)
}

fn original_fields<'a>(
    row: &'a [u8], terminated: bool, header: bool,
    mut field: impl FnMut(usize, &'a [u8], &'a [u8]),
) -> Result<usize,&'static str> {
    let bytes=row.strip_suffix(b"\r").unwrap_or(row);
    if !terminated || memchr3(b'\t',b'\r',b'\n',bytes).is_some() || std::str::from_utf8(bytes).is_err() {
        return Err("invalid_csv");
    }
    let mut cursor=if header { CsvCursor::header() } else { CsvCursor::data() };
    let mut visit=|column,range:(usize,usize)| field(column,raw_value(bytes,range),&bytes[range.0..range.1]);
    cursor.find(bytes,&mut visit,||false).map_err(|_|"invalid_csv")?;
    cursor.finish(bytes.len(),visit).map_err(|_|"invalid_csv")?;
    Ok(cursor.column+1)
}

fn names(path:&Path) -> Result<HashMap<Box<[u8]>,Box<[u8]>>,Issue> {
    const TABLE:&str="stops";
    let mut lines=LineCursor::open(path).map_err(|e|Issue::file(TABLE,e))?;
    let head=lines.next_row().map_err(|e|Issue::file(TABLE,e))?.ok_or(Issue{
        table:TABLE,error:"missing_header",record:None,status:65
    })?;
    let (mut key_column,mut name_column)=(None,None);
    let mut repeated=false;
    let width=original_fields(head.bytes,head.terminated,true,|col,value,_| match value {
        b"stop_id"=>repeated|=key_column.replace(col).is_some(),
        b"stop_name"=>repeated|=name_column.replace(col).is_some(),
        _=>{}
    }).map_err(|e|Issue::row(TABLE,1,e))?;
    let (Some(key_column),Some(name_column),false)=(key_column,name_column,repeated) else {
        return Err(Issue::row(TABLE,1,"invalid_header"));
    };
    let (mut record,mut key_bytes,mut payload_bytes)=(1,0,0);
    let mut names=HashMap::new();
    let mut duplicate=false;
    while let Some(row)=lines.next_row().map_err(|e|Issue::file(TABLE,e))? {
        record+=1;
        let (mut key,mut value)=(&[][..],&[][..]);
        let columns=original_fields(row.bytes,row.terminated,false,|col,canonical,original| {
            if col==key_column { key=canonical; }
            else if col==name_column { value=original; }
        }).map_err(|e|Issue::row(TABLE,record,e))?;
        if width!=columns {
            return Err(Issue::row(TABLE,record,"inconsistent_column_count"));
        }
        if key.is_empty() {
            return Err(Issue::row(TABLE,record,"empty_stop_id"));
        }
        key_bytes+=key.len();
        payload_bytes+=value.len();
        if record>65_537 || key_bytes>2*1024*1024 || payload_bytes>4*1024*1024 {
            return Err(Issue::file(TABLE,FileError::Limit));
        }
        duplicate|=names.insert(key.into(),value.into()).is_some();
    }
    if duplicate {
        return Err(Issue{table:TABLE,error:"duplicate_stop_id",record:None,status:65});
    }
    Ok(names)
}

fn append(buff:&mut impl Write,row:&[u8],name:&[u8],written:&mut usize) -> Result<(),Issue> {
    const TABLE:&str="stop_times";
    *written+=row.len()+name.len()+2;
    if *written>1024*1024*1024 {
        return Err(Issue::file(TABLE,FileError::Limit));
    }
    let (content,end)=row.strip_suffix(b"\r").map_or((row,&b"\n"[..]),|row|(row,&b"\r\n"[..]));
    buff.write_all(content)
        .and_then(|()|buff.write_all(b","))
        .and_then(|()|buff.write_all(name))
        .and_then(|()|buff.write_all(end))
        .map_err(|e|Issue::file(TABLE,e.into()))
}

fn join(path:&Path, trips:&Index, stops:&HashMap<Box<[u8]>,Box<[u8]>>,
        output:&mut impl Write) -> Result<(),Issue> {
    const TABLE:&str="stop_times";
    let mut lines=LineCursor::open(path).map_err(|e|Issue::file(TABLE,e))?;
    let head=lines.next_row().map_err(|e|Issue::file(TABLE,e))?.ok_or(Issue{
        table:TABLE,error:"missing_header",record:None,status:65
    })?;
    let (mut trip_column,mut stop_column)=(None,None);
    let (mut duplicate_trip,mut duplicate_stop,mut existing_name)=(false,false,false);
    let width=original_fields(head.bytes,head.terminated,true,|col,value,_| match value {
        b"trip_id"=>duplicate_trip|=trip_column.replace(col).is_some(),
        b"stop_id"=>duplicate_stop|=stop_column.replace(col).is_some(),
        b"stop_name"=>existing_name=true,
        _=>{},
    }).map_err(|e|Issue::row(TABLE,1,e))?;
    let (Some(trip_column),false)=(trip_column,duplicate_trip) else {
        return Err(Issue::row(TABLE,1,"invalid_header"));
    };
    let mut metadata_error = if stop_column.is_none() || duplicate_stop {
        Some(Issue::row(TABLE,1,"invalid_header"))
    } else if existing_name {
        Some(Issue::row(TABLE,1,"output_column_exists"))
    } else { None };
    let stop_column = stop_column.unwrap_or(usize::MAX);
    let mut written=0;
    if metadata_error.is_none() {
        append(output,head.bytes,b"stop_name",&mut written)?;
    }
    let (mut record,mut selected_row)=(1,1);
    let mut last_trip=Vec::new();
    let mut last_match=false;
    while let Some(row)=lines.next_row().map_err(|e|Issue::file(TABLE,e))? {
        record+=1;
        let (mut trip,mut stop)=(&[][..],&[][..]);
        let columns=original_fields(row.bytes,row.terminated,false,|col,value,_| {
            if col==trip_column { trip=value; }
            if col==stop_column { stop=value; }
        }).map_err(|e|Issue::row(TABLE,record,e))?;
        if width!=columns {
            return Err(Issue::row(TABLE,record,"inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE,record,"empty_trip_id"));
        }
        if last_trip!=trip {
            last_match=trips.find(trip).ok_or_else(||Issue::row(TABLE,record,"unknown_trip_id"))?;
            last_trip.clear();
            last_trip.extend_from_slice(trip);
        }
        if !last_match || metadata_error.is_some() { continue; }
        selected_row+=1;
        let failure=if stop.is_empty() {
            Some("empty_stop_id")
        } else {
            match stops.get(stop) {
                None => Some("unknown_stop_id"),
                Some(name) if name.is_empty() || name.as_ref()==b"\"\"" => Some("empty_stop_name"),
                Some(name) => {
                    append(output,row.bytes,name,&mut written)?;
                    None
                }
            }
        };
        metadata_error=failure.map(|error|Issue::row(TABLE,selected_row,error));
    }
    metadata_error.map_or(Ok(()),Err)
}

fn run(trip_path:&Path,stop_path:&Path,source:&Path,route:&[u8],output:&Path)->Result<(),Issue> {
    if route.is_empty() || memchr3(b'\t',b'\r',b'\n',route).is_some() || std::str::from_utf8(route).is_err() {
        return Err(Issue{table:"arguments",error:"invalid_route_id",record:None,status:64});
    }
    let trips=build(trip_path,route,false)?;
    let stops=names(stop_path)?;
    let io_error=|error:io::Error|Issue::file("stop_times",error.into());
    let mut pending=prepare_output(output).map_err(io_error)?;
    {
        let mut out=io::BufWriter::with_capacity(64*1024,pending.as_file_mut());
        join(source,&trips,&stops,&mut out)?;
        out.flush().map_err(io_error)?;
    }
    let destination=match std::fs::symlink_metadata(output) {
        Ok(metadata) if !metadata.is_file() => {
            return Err(Issue{table:"output",error:"output_not_regular",record:None,status:65})
        }
        Ok(metadata)=>Some((metadata.dev(),metadata.ino())),
        Err(err) if err.kind()==io::ErrorKind::NotFound => None,
        Err(err)=>return Err(io_error(err)),
    };
    for path in [trip_path,stop_path,source] {
        let input=std::fs::metadata(path).map_err(io_error)?;
        if destination==Some((input.dev(),input.ino())) {
            return Err(Issue{table:"output",error:"output_input_alias",record:None,status:65});
        }
    }
    pending.persist(output).map_err(|error|io_error(error.error))?;
    Ok(())
}

fn main() -> ExitCode {
    let [trips,stops,stop_times,route,output] = match paths(HELP) {
        Ok(arguments) => arguments,
        Err(status) => return status.into(),
    };
    match run(&trips,&stops,&stop_times,route.as_os_str().as_encoded_bytes(),&output) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Issue {table,error,record,status}) => {
            if table=="output" {
                eprintln!("{{\"error\":\"{error}\"}}");
            } else {
                let record=record.map_or_else(||"null".to_owned(),|value|value.to_string());
                eprintln!("{{\"error\":\"{error}\",\"table\":\"{table}\",\"record\":{record}}}");
            }
            status.into()
        }
    }
}
