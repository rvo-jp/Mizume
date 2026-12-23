use std::num::NonZeroU16;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Shape {
    Legacy,
    Encoded,
    Published,
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct Legacy(pub u8);

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Encoded {
    Decimal(u8),
    Offset(NonZeroU16),
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct Published(u8);

impl Published {
    pub fn rows(self) -> u8 {
        self.0
    }
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Count {
    Legacy(Legacy),
    Encoded(Encoded),
    Published(Published),
}

impl Count {
    pub const fn meaning(self) -> u16 {
        match self {
            Self::Legacy(Legacy(value))
            | Self::Encoded(Encoded::Decimal(value))
            | Self::Published(Published(value)) => value as u16,
            Self::Encoded(Encoded::Offset(value)) => value.get() - 1,
        }
    }
}

mod sealed {
    pub trait Representation {}
}

pub trait Representation: sealed::Representation + Sized + 'static {
    const SHAPE: Shape;

    fn from_count(value: Count) -> Option<Self>;
    fn into_count(self) -> Count;
}

macro_rules! representation {
    ($kind:ident) => {
        impl sealed::Representation for $kind {}

        impl Representation for $kind {
            const SHAPE: Shape = Shape::$kind;

            fn from_count(value: Count) -> Option<Self> {
                match value {
                    Count::$kind(value) => Some(value),
                    _ => None,
                }
            }

            fn into_count(self) -> Count {
                Count::$kind(self)
            }
        }
    };
}

representation!(Legacy);
representation!(Encoded);
representation!(Published);

pub const fn decimal(input: Legacy) -> Option<Encoded> {
    Some(Encoded::Decimal(input.0))
}

pub const fn offset(input: Legacy) -> Option<Encoded> {
    match NonZeroU16::new(input.0 as u16 + 1) {
        Some(value) => Some(Encoded::Offset(value)),
        None => None,
    }
}

pub const fn offset_revised(input: Legacy) -> Option<Encoded> {
    if input.0 == u8::MAX {
        decimal(input)
    } else {
        offset(input)
    }
}

impl TryFrom<Encoded> for Published {
    type Error = ();

    fn try_from(input: Encoded) -> Result<Published, ()> {
        let Encoded::Offset(value) = input else {
            return Err(());
        };
        u8::try_from(value.get() - 1).map(Published).map_err(|_| ())
    }
}

pub fn publish(input: Encoded) -> Option<Published> {
    Published::try_from(input).ok()
}

pub fn direct(input: Legacy) -> Option<Published> {
    Some(Published(input.0))
}

pub fn clamp(input: Legacy) -> Option<Published> {
    Some(Published(input.0.min(u8::MAX - 1)))
}
