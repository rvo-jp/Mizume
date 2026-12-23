use backend::{Cached, Found, Local, Lookup, Remote};
use std::future::Future;
#[cfg(not(local_only))]
use std::pin::Pin;
use std::pin::pin;
use std::task::{Context, Poll, Waker};
use std::thread;

#[cfg(not(local_only))]
macro_rules! worker_lookup {
    ($registry:ident { $($variant:ident($backend:ty)),+ $(,)? }) => {
        enum $registry {
            $($variant($backend)),+
        }

        impl $registry {
            fn prepare<'a>(&'a self, key: &'a str) -> Pin<Box<dyn Future<Output = Found> + Send + 'a>> {
                // Call while the registry is still on the origin thread.
                match self {
                    $(Self::$variant(backend) => Box::pin(Lookup::lookup(backend, key))),+
                }
            }

            #[cfg(defer_preparation)]
            fn defer<'a>(&'a self, key: &'a str) -> impl Future<Output = Found> + Send + 'a {
                // This future would move a borrow of the entire registry.
                async move {
                    match self {
                        $(Self::$variant(backend) => Lookup::lookup(backend, key).await),+
                    }
                }
            }
        }
    };
}

#[cfg(not(local_only))]
worker_lookup!(WorkerBackends { Remote(Remote), Cached(Cached) });

fn main() {
    let key = String::from("week");
    let origin = thread::current().id();

    // This thread-safe backend has a non-Send future.
    let local = Local;
    require_shareable(&local);
    let found = finish(local.lookup(&key));
    assert_eq!(found.length, 7);
    assert_eq!(found.prepared_on, origin);
    assert_eq!(found.completed_on, origin);
    println!("local lookup");

    #[cfg(not(local_only))]
    for (backend, expected) in [
        (WorkerBackends::Remote(Remote), 5),
        (WorkerBackends::Cached(Cached::new(2)), 6),
    ] {
        let request = backend.prepare(&key);
        #[cfg(not(detached))]
        let found = thread::scope(|scope| scope.spawn(|| finish(request)).join().unwrap());
        #[cfg(detached)]
        let found = thread::spawn(|| finish(request)).join().unwrap();
        assert_eq!(found.length, expected);
        assert_eq!(found.prepared_on, origin);
        assert_ne!(found.completed_on, origin);
        println!("scoped worker lookup");
    }

    #[cfg(not(local_only))]
    {
        // This Remote-only dispatcher prepares the request on the worker.
        let remote = Remote;
        let found = thread::scope(|scope| {
            scope
                .spawn(|| finish(async { remote.lookup(&key).await }))
                .join()
                .unwrap()
        });
        assert_eq!(found.length, 5);
        assert_ne!(found.prepared_on, origin);
        assert_eq!(found.prepared_on, found.completed_on);
        println!("deferred preparation ran on worker");
    }

    #[cfg(local_only)]
    {
        assert_eq!(finish(Remote.lookup(&key)).length, 5);
        assert_eq!(finish(Cached::new(2).lookup(&key)).length, 6);
    }
}

fn require_shareable<T: Send + Sync>(_: &T) {}

#[cfg(generic_future)]
fn generic<T: Lookup + Send + Sync>(backend: &T, key: &str) -> impl Future<Output = Found> + Send {
    backend.lookup(key)
}

// All three fixture backends self-wake once before completing.
fn finish(future: impl Future<Output = Found>) -> Found {
    let mut future = pin!(future);
    let mut context = Context::from_waker(Waker::noop());
    assert!(future.as_mut().poll(&mut context).is_pending());
    let Poll::Ready(found) = future.poll(&mut context) else {
        panic!("fixture lookup did not complete on the second poll");
    };
    found
}
