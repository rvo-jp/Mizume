#![allow(async_fn_in_trait)]

use std::future::{Future, poll_fn};
use std::rc::Rc;
use std::task::Poll;
use std::thread::{self, ThreadId};

pub trait Lookup {
    async fn lookup(&self, key: &str) -> Found;
}

#[derive(Debug)]
pub struct Found {
    pub length: usize,
    pub prepared_on: ThreadId,
    pub completed_on: ThreadId,
}

impl Found {
    fn completed(length: usize, prepared_on: ThreadId) -> Self {
        Self {
            length,
            prepared_on,
            completed_on: thread::current().id(),
        }
    }
}

pub struct Remote;

impl Lookup for Remote {
    fn lookup(&self, key: &str) -> impl Future<Output = Found> {
        let prepared_on = thread::current().id();
        async move {
            let length = key.len() + 1;
            #[cfg(revised)]
            let length = Rc::new(length);
            pause_once().await;
            #[cfg(revised)]
            let length = *length;
            Found::completed(length, prepared_on)
        }
    }
}

pub struct Cached(Rc<usize>);

impl Cached {
    pub fn new(offset: usize) -> Self {
        Self(Rc::new(offset))
    }
}

// The backend is thread-local, but the lookup future carries only a snapshot.
impl Lookup for Cached {
    fn lookup(&self, key: &str) -> impl Future<Output = Found> {
        let offset = *self.0;
        let prepared_on = thread::current().id();
        async move {
            pause_once().await;
            Found::completed(key.len() + offset, prepared_on)
        }
    }
}

pub struct Local;

impl Lookup for Local {
    fn lookup(&self, key: &str) -> impl Future<Output = Found> {
        let prepared_on = thread::current().id();
        async move {
            let length = Rc::new(key.len() + 3);
            pause_once().await;
            Found::completed(*length, prepared_on)
        }
    }
}

async fn pause_once() {
    let mut paused = false;
    poll_fn(|cx| {
        if paused {
            return Poll::Ready(());
        }
        paused = true;
        cx.waker().wake_by_ref();
        Poll::Pending
    })
    .await
}
