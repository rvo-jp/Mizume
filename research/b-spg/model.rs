mod kernel {
    use std::{
        fs::{self, File, OpenOptions},
        io::{Read, Write},
        path::{Path, PathBuf},
    };

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Output {
        Count,
        Detail,
        Ledger,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Role {
        Orders,
        Categories,
        DetailMode,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub struct Input(pub Role, pub u32);

    pub struct Pin {
        pub input: Input,
        pub path: PathBuf,
        pub expected: Vec<u8>,
    }

    pub struct Authority {
        pub orders: Pin,
        pub categories: Pin,
        pub detail_mode: Pin,
        pub use_version: u32,
        pub ledger_publication_version: u32,
        pub proofs: Vec<Obligation>,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Obligation {
        UseCategories(Input, u32),
        PublishLedger(Input, u32),
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Event {
        Check(Obligation),
        Open(Input),
        Consume(Input),
    }

    #[derive(Debug, Eq, PartialEq)]
    pub enum Refusal {
        Missing(Obligation),
        WrongRole(Input),
        InputUnavailable(Input),
        UnapprovedBytes(Input),
        InvalidRow,
        InvalidJoin,
        UnresolvedDependencies,
        DestinationUnavailable,
    }

    pub struct Run {
        pub events: Vec<Event>,
        pub result: Result<(), Refusal>,
    }

    pub fn execute(output: Output, authority: &Authority, destination: &Path) -> Run {
        let mut evaluation = Evaluation {
            authority,
            events: Vec::new(),
        };
        let result = evaluation.build(output).and_then(|candidate| {
            evaluation.authorize_publication(output)?;
            publish(destination, candidate.as_bytes())
        });
        Run {
            events: evaluation.events,
            result,
        }
    }

    struct Evaluation<'a> {
        authority: &'a Authority,
        events: Vec<Event>,
    }

    impl Evaluation<'_> {
        fn build(&mut self, output: Output) -> Result<String, Refusal> {
            match output {
                Output::Count => self.count(),
                Output::Ledger => {
                    let (_, amount, category) = self.ledger()?;
                    Ok(format!("{category},{amount}\n"))
                }
                Output::Detail => match self.read(Role::DetailMode)?.as_str() {
                    "count\n" => self.count(),
                    "category\n" => {
                        let (customer, amount, category) = self.ledger()?;
                        Ok(format!("{customer},{category},{amount}\n"))
                    }
                    "opaque\n" => Err(Refusal::UnresolvedDependencies),
                    _ => Err(Refusal::InvalidRow),
                },
            }
        }

        fn count(&mut self) -> Result<String, Refusal> {
            row(&self.read(Role::Orders)?)?;
            Ok(String::from("1\n"))
        }

        fn ledger(&mut self) -> Result<(u32, i32, String), Refusal> {
            let orders = self.read(Role::Orders)?;
            let (customer, amount) = row(&orders)?;
            let amount: i32 = amount.parse().map_err(|_| Refusal::InvalidRow)?;
            let categories = self.read(Role::Categories)?;
            let (category_customer, category) = row(&categories)?;
            if amount < 0 || customer != category_customer {
                return Err(Refusal::InvalidJoin);
            }
            Ok((customer, amount, category.to_owned()))
        }

        fn read(&mut self, role: Role) -> Result<String, Refusal> {
            let pin = match role {
                Role::Orders => &self.authority.orders,
                Role::Categories => &self.authority.categories,
                Role::DetailMode => &self.authority.detail_mode,
            };
            if pin.input.0 != role {
                return Err(Refusal::WrongRole(pin.input));
            }
            if role == Role::Categories {
                self.check(Obligation::UseCategories(
                    pin.input,
                    self.authority.use_version,
                ))?;
            }
            let file = File::open(&pin.path).map_err(|_| Refusal::InputUnavailable(pin.input))?;
            self.events.push(Event::Open(pin.input));
            let bytes = capture(file, pin)?;
            let text = String::from_utf8(bytes).map_err(|_| Refusal::InvalidRow)?;
            self.events.push(Event::Consume(pin.input));
            Ok(text)
        }

        fn authorize_publication(&mut self, output: Output) -> Result<(), Refusal> {
            if output == Output::Ledger {
                let categories = self.events.iter().find_map(|event| match event {
                    Event::Consume(input @ Input(Role::Categories, _)) => Some(*input),
                    _ => None,
                });
                self.check(Obligation::PublishLedger(
                    categories.ok_or(Refusal::UnresolvedDependencies)?,
                    self.authority.ledger_publication_version,
                ))?;
            }
            Ok(())
        }

        fn check(&mut self, obligation: Obligation) -> Result<(), Refusal> {
            self.events.push(Event::Check(obligation));
            if self.authority.proofs.contains(&obligation) {
                Ok(())
            } else {
                Err(Refusal::Missing(obligation))
            }
        }
    }

    fn capture(file: File, pin: &Pin) -> Result<Vec<u8>, Refusal> {
        let mut observed = Vec::new();
        file.take(pin.expected.len() as u64 + 1)
            .read_to_end(&mut observed)
            .map_err(|_| Refusal::InputUnavailable(pin.input))?;
        if observed != pin.expected {
            return Err(Refusal::UnapprovedBytes(pin.input));
        }
        Ok(observed)
    }

    fn row(input: &str) -> Result<(u32, &str), Refusal> {
        let (customer, value) = input
            .strip_suffix('\n')
            .and_then(|line| line.split_once(','))
            .filter(|(_, value)| !value.contains([',', '\n', '\r']))
            .ok_or(Refusal::InvalidRow)?;
        let customer = customer.parse().map_err(|_| Refusal::InvalidRow)?;
        Ok((customer, value))
    }

    fn publish(destination: &Path, candidate: &[u8]) -> Result<(), Refusal> {
        let stage = destination.with_added_extension("stage");
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&stage)
            .map_err(|_| Refusal::DestinationUnavailable)?;
        let result = file.write_all(candidate);
        drop(file);
        if result
            .and_then(|()| fs::rename(&stage, destination))
            .is_err()
        {
            let _ = fs::remove_file(stage);
            return Err(Refusal::DestinationUnavailable);
        }
        Ok(())
    }

    #[cfg(test)]
    mod capture_tests {
        use super::*;
        use crate::tests::Sandbox;

        #[test]
        fn an_open_descriptor_survives_retargeting_but_does_not_freeze_contents() {
            let sandbox = Sandbox::new();
            let path = sandbox.path("category");
            let replacement = sandbox.path("replacement");
            let alias = sandbox.path("alias");
            fs::write(&path, b"7,general\n").unwrap();
            fs::hard_link(&path, &alias).unwrap();
            let first_handle = File::open(&path).unwrap();
            let second_handle = File::open(&path).unwrap();
            let pin = Pin {
                input: Input(Role::Categories, 5),
                path,
                expected: b"7,general\n".to_vec(),
            };

            fs::write(&replacement, b"7,business\n").unwrap();
            fs::rename(&replacement, &pin.path).unwrap();
            let captured = capture(first_handle, &pin).unwrap();
            assert_eq!(captured, pin.expected);
            assert_eq!(fs::read(&pin.path).unwrap(), b"7,business\n");

            fs::write(&alias, b"7,business\n").unwrap();
            assert_eq!(
                capture(second_handle, &pin),
                Err(Refusal::UnapprovedBytes(pin.input))
            );
            assert_eq!(captured, b"7,general\n");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::kernel::*;
    use std::{
        fs,
        path::PathBuf,
        sync::atomic::{AtomicU64, Ordering},
    };

    pub struct Sandbox(PathBuf);

    impl Sandbox {
        pub fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let id = NEXT.fetch_add(1, Ordering::Relaxed);
            let path = std::env::current_exe()
                .expect("locate the test executable")
                .with_file_name(format!("spg-model-{}-{id}", std::process::id()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }

        pub fn path(&self, name: &str) -> PathBuf {
            self.0.join(name)
        }

        fn pin(&self, role: Role, version: u32, name: &str, contents: &str) -> Pin {
            let path = self.path(name);
            fs::write(&path, contents).unwrap();
            Pin {
                input: Input(role, version),
                path,
                expected: contents.as_bytes().to_vec(),
            }
        }

        fn fixture(&self, mode: &str) -> Authority {
            Authority {
                orders: self.pin(Role::Orders, 5, "orders.csv", "7,120\n"),
                categories: self.pin(Role::Categories, 5, "categories.csv", "7,general\n"),
                detail_mode: self.pin(Role::DetailMode, 8, "mode", mode),
                use_version: 1,
                ledger_publication_version: 2,
                proofs: Vec::new(),
            }
        }
    }

    impl Drop for Sandbox {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn an_unused_or_unobservable_branch_never_opens_the_protected_input() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("count\n");
        let dest = sandbox.path("report");
        fs::remove_file(&authority.categories.path).unwrap();
        let count = execute(Output::Count, &authority, &dest);
        assert_eq!(count.result, Ok(()));
        assert_eq!(
            count.events,
            [
                Event::Open(Input(Role::Orders, 5)),
                Event::Consume(Input(Role::Orders, 5)),
            ]
        );
        let detail = execute(Output::Detail, &authority, &dest);
        assert_eq!(detail.result, Ok(()));
        assert_eq!(
            detail.events,
            [
                Event::Open(Input(Role::DetailMode, 8)),
                Event::Consume(Input(Role::DetailMode, 8)),
                Event::Open(Input(Role::Orders, 5)),
                Event::Consume(Input(Role::Orders, 5)),
            ]
        );

        authority.detail_mode = sandbox.pin(Role::DetailMode, 9, "mode", "opaque\n");
        let blocked = execute(Output::Detail, &authority, &dest);
        assert_eq!(blocked.result, Err(Refusal::UnresolvedDependencies));
        assert_eq!(
            blocked.events,
            [
                Event::Open(authority.detail_mode.input),
                Event::Consume(authority.detail_mode.input),
            ]
        );
        assert_eq!(fs::read(&dest).unwrap(), b"1\n");
    }

    #[test]
    fn protected_input_requires_a_role_input_and_policy_specific_permission_before_open() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("detail");
        let categories = authority.categories.input;
        let use_categories = Obligation::UseCategories(categories, 1);
        fs::remove_file(&authority.categories.path).unwrap();
        for wrong in [
            Obligation::UseCategories(Input(Role::Orders, 5), 1),
            Obligation::UseCategories(Input(Role::Categories, 4), 1),
            Obligation::UseCategories(categories, 0),
            Obligation::PublishLedger(categories, 2),
        ] {
            authority.proofs = vec![wrong];
            let blocked = execute(Output::Detail, &authority, &dest);
            assert_eq!(blocked.result, Err(Refusal::Missing(use_categories)));
            assert_eq!(blocked.events.last(), Some(&Event::Check(use_categories)));
            assert!(!blocked.events.contains(&Event::Open(categories)));
            assert!(!dest.exists());
        }
        authority.proofs = vec![use_categories];
        assert_eq!(
            execute(Output::Detail, &authority, &dest).result,
            Err(Refusal::InputUnavailable(categories))
        );
        fs::write(&authority.categories.path, &authority.categories.expected).unwrap();
        let detail = execute(Output::Detail, &authority, &dest);
        assert_eq!(detail.result, Ok(()));
        assert!(detail.events.ends_with(&[
            Event::Check(use_categories),
            Event::Open(categories),
            Event::Consume(categories),
        ]));
        assert_eq!(fs::read(&dest).unwrap(), b"7,general,120\n");
        authority.categories = sandbox.pin(Role::Categories, 6, "categories.csv", "9,business\n");
        authority.proofs = vec![Obligation::UseCategories(authority.categories.input, 1)];
        assert_eq!(
            execute(Output::Detail, &authority, &dest).result,
            Err(Refusal::InvalidJoin)
        );
        assert_eq!(fs::read(&dest).unwrap(), b"7,general,120\n");
    }

    #[test]
    fn retarget_after_authority_observation_cannot_publish_with_the_old_pin() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("ledger");
        let input = authority.categories.input;
        authority.proofs = vec![
            Obligation::UseCategories(input, 1),
            Obligation::PublishLedger(input, 2),
        ];
        assert_eq!(execute(Output::Ledger, &authority, &dest).result, Ok(()));
        assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");

        let replacement = sandbox.path("replacement.csv");
        fs::write(&replacement, b"7,business\n").unwrap();
        fs::rename(&replacement, &authority.categories.path).unwrap();
        let blocked = execute(Output::Ledger, &authority, &dest);
        assert_eq!(blocked.result, Err(Refusal::UnapprovedBytes(input)));
        assert_eq!(blocked.events.last(), Some(&Event::Open(input)));
        assert!(!blocked.events.contains(&Event::Consume(input)));
        assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");

        authority.categories = sandbox.pin(Role::Categories, 6, "categories.csv", "7,business\n");
        authority.ledger_publication_version = 3;
        let revised = authority.categories.input;
        let use_revised = Obligation::UseCategories(revised, 1);
        let publish_revised = Obligation::PublishLedger(revised, 3);
        for wrong in [
            Obligation::PublishLedger(input, 3),
            Obligation::PublishLedger(revised, 2),
            Obligation::PublishLedger(Input(Role::Orders, 6), 3),
        ] {
            authority.proofs = vec![use_revised, wrong];
            let blocked = execute(Output::Ledger, &authority, &dest);
            assert_eq!(blocked.result, Err(Refusal::Missing(publish_revised)));
            assert!(
                blocked
                    .events
                    .ends_with(&[Event::Consume(revised), Event::Check(publish_revised),])
            );
            assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");
            assert!(!dest.with_added_extension("stage").exists());
        }
        authority.proofs = vec![use_revised, publish_revised];
        assert_eq!(execute(Output::Ledger, &authority, &dest).result, Ok(()));
        assert_eq!(fs::read(&dest).unwrap(), b"business,120\n");
    }
}
