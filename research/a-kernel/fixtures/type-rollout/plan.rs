use std::collections::BTreeSet;

include!("channels.rs");

fn main() {
    let senders = CHANNELS
        .iter()
        .map(|(sender, _)| sender)
        .collect::<BTreeSet<_>>();
    let readers = CHANNELS
        .iter()
        .map(|(_, reader)| reader)
        .collect::<BTreeSet<_>>();
    for reader in &readers {
        println!("expand {reader}");
    }
    for sender in senders {
        println!("switch {sender}");
    }
    for reader in readers {
        println!("retire {reader}");
    }
}
