//! Strict CSV framing and raw field ranges across bounded read windows.
use memchr::{memchr2, memchr3};

#[derive(Clone, Copy)]
enum Mode {
    Start,
    Bare,
    Quoted,
    AfterQuote,
    CarriageReturn,
    Bom(usize),
}

pub struct CsvCursor {
    mode: Mode,
    scanned: usize,
    pub column: usize,
    field_start: usize,
    pub data_start: usize,
    pub data_end: usize,
}

impl CsvCursor {
    pub fn header() -> Self {
        Self::new(Mode::Bom(0))
    }

    pub fn data() -> Self {
        Self::new(Mode::Start)
    }

    fn new(mode: Mode) -> Self {
        Self {
            mode,
            scanned: 0,
            column: 0,
            field_start: 0,
            data_start: 0,
            data_end: 0,
        }
    }

    pub fn finish(
        &mut self,
        row_len: usize,
        mut field: impl FnMut(usize, (usize, usize)),
    ) -> Result<(), &'static str> {
        match self.mode {
            Mode::Quoted => return Err("unclosed_quote"),
            Mode::CarriageReturn => return Err("bare_carriage_return"),
            _ => {}
        }
        self.data_end = row_len;
        field(self.column, (self.field_start, self.data_end));
        Ok(())
    }

    pub fn find(
        &mut self,
        chunk: &[u8],
        mut field: impl FnMut(usize, (usize, usize)),
        mut continue_after_quoted_nul: impl FnMut() -> bool,
    ) -> Result<Option<usize>, (usize, &'static str)> {
        let mut at = 0;
        while at < chunk.len() {
            let rest = &chunk[at..];
            at += match self.mode {
                Mode::Quoted => memchr2(b'"', 0, rest).unwrap_or(rest.len()),
                Mode::Bare => {
                    let ending = memchr3(b',', b'\r', b'\n', rest).unwrap_or(rest.len());
                    memchr2(b'"', 0, &rest[..ending]).unwrap_or(ending)
                }
                _ => 0,
            };
            let Some(&byte) = chunk.get(at) else { break };
            let position = self.scanned + at;
            if let Mode::Bom(seen) = self.mode {
                if b"\xef\xbb\xbf"[seen] == byte {
                    if seen == 2 {
                        self.mode = Mode::Start;
                        self.data_start = 3;
                        self.field_start = 3;
                    } else {
                        self.mode = Mode::Bom(seen + 1);
                    }
                    at += 1;
                    continue;
                }
                self.mode = if seen == 0 { Mode::Start } else { Mode::Bare };
            }
            if matches!(self.mode, Mode::CarriageReturn) {
                if byte != b'\n' {
                    return Err((at, "bare_carriage_return"));
                }
                self.data_end = position - 1;
                field(self.column, (self.field_start, self.data_end));
                return Ok(Some(at));
            }
            if byte == 0 {
                if matches!(self.mode, Mode::Quoted) && continue_after_quoted_nul() {
                    at += 1;
                    continue;
                }
                return Err((at, "nul_byte"));
            }
            match (self.mode, byte) {
                (Mode::Quoted, b'"') => self.mode = Mode::AfterQuote,
                (Mode::Quoted, _) => {}
                (_, b',') => {
                    field(self.column, (self.field_start, position));
                    self.field_start = position + 1;
                    self.column += 1;
                    self.mode = Mode::Start;
                }
                (_, b'\n') => {
                    self.data_end = position;
                    field(self.column, (self.field_start, position));
                    return Ok(Some(at));
                }
                (_, b'\r') => self.mode = Mode::CarriageReturn,
                (Mode::Start | Mode::AfterQuote, b'"') => self.mode = Mode::Quoted,
                (Mode::Bare, b'"') => return Err((at, "quote_in_unquoted_field")),
                (Mode::AfterQuote, _) => return Err((at, "unexpected_byte_after_quote")),
                _ => self.mode = Mode::Bare,
            }
            at += 1;
        }
        self.scanned += chunk.len();
        Ok(None)
    }
}
