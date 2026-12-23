use std::{
    collections::{BTreeMap, btree_map::Entry},
    future::{Future, poll_fn},
    pin::pin,
    task::Poll,
};

use tokio::io::{AsyncReadExt, AsyncWriteExt, BufWriter, DuplexStream, duplex};

const ROW: &[u8] = b"row=42\n";
const PREFIX: usize = 3;

fn run(future: impl Future<Output = ()>) {
    tokio::runtime::Builder::new_current_thread()
        .build()
        .unwrap()
        .block_on(future);
}

async fn drop_after_pending(future: impl Future) {
    let mut future = pin!(future);
    poll_fn(|context| {
        assert!(future.as_mut().poll(context).is_pending());
        Poll::Ready(())
    })
    .await;
}

async fn drain(mut reader: DuplexStream) -> Vec<u8> {
    let mut output = Vec::new();
    reader.read_to_end(&mut output).await.unwrap();
    output
}

async fn resume_cursor(interleaved: &[u8]) -> Vec<u8> {
    let (mut writer, reader) = duplex(PREFIX);
    let mut remaining = ROW;
    drop_after_pending(writer.write_all_buf(&mut remaining)).await;
    assert_eq!(remaining, &ROW[PREFIX..]);

    let output = tokio::spawn(drain(reader));
    writer.write_all(interleaved).await.unwrap();
    writer.write_all_buf(&mut remaining).await.unwrap();
    drop(writer);
    output.await.unwrap()
}

#[test]
fn resumption_preserves_one_report_on_the_continuous_uninterleaved_stream() {
    run(async {
        let (mut writer, reader) = duplex(PREFIX);
        drop_after_pending(writer.write_all(ROW)).await;
        let output = tokio::spawn(drain(reader));
        writer.write_all(ROW).await.unwrap();
        drop(writer);
        assert_eq!(output.await.unwrap(), [&ROW[..PREFIX], ROW].concat());

        assert_eq!(resume_cursor(b"").await, ROW);
        assert_eq!(
            resume_cursor(b"other\n").await,
            [&ROW[..PREFIX], b"other\n", &ROW[PREFIX..]].concat()
        );
    });
}

#[test]
fn writer_progress_is_local_to_the_writer_and_its_buffer() {
    run(async {
        let (mut writer, old_reader) = duplex(PREFIX);
        let mut remaining = ROW;
        drop_after_pending(writer.write_all_buf(&mut remaining)).await;
        let (replacement, new_reader) = duplex(ROW.len());
        writer = replacement;
        assert_eq!(drain(old_reader).await, &ROW[..PREFIX]);

        writer.write_all_buf(&mut remaining).await.unwrap();
        drop(writer);
        assert_eq!(drain(new_reader).await, &ROW[PREFIX..]);

        let mut delivered = Vec::new();
        {
            let mut writer = BufWriter::with_capacity(32, &mut delivered);
            let mut remaining = ROW;
            writer.write_all_buf(&mut remaining).await.unwrap();
            assert!(remaining.is_empty());
            assert!(writer.get_ref().is_empty());
        }
        assert!(delivered.is_empty());
    });
}

#[derive(Debug, PartialEq, Eq)]
struct SenderEvidence {
    remaining: usize,
    reply_bytes: usize,
}

async fn send_and_lose_reply(commit: bool) -> (SenderEvidence, Vec<Vec<u8>>) {
    let (mut sender, mut receiver) = duplex(ROW.len());
    let mut remaining = ROW;
    sender.write_all_buf(&mut remaining).await.unwrap();
    sender.flush().await.unwrap();

    let mut record = vec![0; ROW.len()];
    receiver.read_exact(&mut record).await.unwrap();
    let published = if commit { vec![record] } else { Vec::new() };
    drop(receiver);
    let reply_bytes = sender.read(&mut [0]).await.unwrap();
    (
        SenderEvidence {
            remaining: remaining.len(),
            reply_bytes,
        },
        published,
    )
}

#[derive(Default)]
struct CommittedReports(BTreeMap<u16, Vec<u8>>);

impl CommittedReports {
    fn publish(&mut self, id: u16, record: &[u8]) -> Result<(), &'static str> {
        match self.0.entry(id) {
            Entry::Vacant(slot) => {
                slot.insert(record.to_vec());
                Ok(())
            }
            Entry::Occupied(slot) if slot.get() == record => Ok(()),
            Entry::Occupied(_) => Err("the operation ID already names a different report"),
        }
    }
}

#[test]
fn the_same_sender_evidence_admits_two_different_commit_histories() {
    run(async {
        let (uncommitted, no_reports) = send_and_lose_reply(false).await;
        let (committed, one_report) = send_and_lose_reply(true).await;
        assert_eq!(
            uncommitted,
            SenderEvidence {
                remaining: 0,
                reply_bytes: 0
            }
        );
        assert_eq!(uncommitted, committed);
        assert_eq!(no_reports.len(), 0);
        assert_eq!(one_report, vec![ROW]);

        let mut retried = one_report.clone();
        retried.push(ROW.to_vec());
        assert_eq!(retried.len(), 2);

        for published in [no_reports, one_report] {
            let mut receiver = CommittedReports::default();
            if let Some(prior) = published.first() {
                receiver.publish(41, prior).unwrap();
            }
            receiver.publish(41, ROW).unwrap();
            assert_eq!(receiver.0.len(), 1);
            assert!(receiver.publish(41, b"other report").is_err());
            receiver.publish(42, ROW).unwrap();
            assert_eq!(receiver.0.len(), 2);
        }
    });
}
