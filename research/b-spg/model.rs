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
        input: Input,
        state: PinState,
        permissions: Vec<Obligation>,
    }

    enum PinState {
        Source { path: PathBuf, expected: Vec<u8> },
        Captured(String),
    }

    impl Pin {
        pub fn new(input: Input, path: PathBuf, expected: Vec<u8>) -> Self {
            Self {
                input,
                state: PinState::Source { path, expected },
                permissions: Vec::new(),
            }
        }

        // Only the trusted authority records decisions, for this registration.
        pub fn record_authority_decisions(&mut self, permissions: Vec<Obligation>) {
            self.permissions = permissions;
        }

        fn check(&self, events: &mut Vec<Event>, obligation: Obligation) -> Result<(), Refusal> {
            events.push(Event::Check(obligation));
            if self.permissions.contains(&obligation) {
                Ok(())
            } else {
                Err(Refusal::Missing(obligation))
            }
        }

        fn read(
            &mut self,
            role: Role,
            use_version: u32,
            events: &mut Vec<Event>,
        ) -> Result<&str, Refusal> {
            if self.input.0 != role {
                return Err(Refusal::WrongRole(self.input));
            }
            if role == Role::Categories {
                self.check(events, Obligation::UseCategories(self.input, use_version))?;
            }
            if let PinState::Source { path, expected } = &self.state {
                if self.input.0 == Role::Categories {
                    self.check(events, Obligation::CaptureCategories(self.input))?;
                }
                let file = File::open(path).map_err(|_| Refusal::InputUnavailable(self.input))?;
                events.push(Event::Open(self.input));
                let bytes = capture(file, self.input, expected)?;
                self.state =
                    PinState::Captured(String::from_utf8(bytes).map_err(|_| Refusal::InvalidRow)?);
                events.push(Event::Captured(self.input));
            }
            let PinState::Captured(contents) = &self.state else {
                unreachable!("capture is stored after validation")
            };
            events.push(Event::Consume(self.input));
            Ok(contents)
        }
    }

    pub struct Authority {
        pub orders: Pin,
        pub categories: Pin,
        pub detail_mode: Pin,
        pub use_version: u32,
        pub ledger_publication_version: u32,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Obligation {
        CaptureCategories(Input),
        UseCategories(Input, u32),
        PublishLedger(Input, u32),
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Event {
        Check(Obligation),
        Open(Input),
        Captured(Input),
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

    pub fn execute(output: Output, authority: &mut Authority, destination: &Path) -> Run {
        let mut evaluation = Evaluation {
            authority,
            events: Vec::new(),
        };
        let result = evaluation
            .build(output)
            .and_then(|candidate| publish(destination, candidate.as_bytes()));
        Run {
            events: evaluation.events,
            result,
        }
    }

    struct Evaluation<'a> {
        authority: &'a mut Authority,
        events: Vec<Event>,
    }

    impl Evaluation<'_> {
        fn build(&mut self, output: Output) -> Result<String, Refusal> {
            match output {
                Output::Count => self.count(),
                Output::Ledger => {
                    let (_, amount, category) =
                        self.ledger(Some(self.authority.ledger_publication_version))?;
                    Ok(format!("{category},{amount}\n"))
                }
                Output::Detail => match self.authority.detail_mode.read(
                    Role::DetailMode,
                    self.authority.use_version,
                    &mut self.events,
                )? {
                    "count\n" => self.count(),
                    "category\n" => {
                        let (customer, amount, category) = self.ledger(None)?;
                        Ok(format!("{customer},{category},{amount}\n"))
                    }
                    "opaque\n" => Err(Refusal::UnresolvedDependencies),
                    _ => Err(Refusal::InvalidRow),
                },
            }
        }

        fn count(&mut self) -> Result<String, Refusal> {
            self.order()?;
            Ok(String::from("1\n"))
        }

        fn order(&mut self) -> Result<(u32, &str), Refusal> {
            row(self.authority.orders.read(
                Role::Orders,
                self.authority.use_version,
                &mut self.events,
            )?)
        }

        fn ledger(
            &mut self,
            publication_version: Option<u32>,
        ) -> Result<(u32, i32, String), Refusal> {
            let (customer, amount) = self.order()?;
            let amount: i32 = amount.parse().map_err(|_| Refusal::InvalidRow)?;
            let categories = &mut self.authority.categories;
            let (category_customer, category) = row(categories.read(
                Role::Categories,
                self.authority.use_version,
                &mut self.events,
            )?)?;
            if amount < 0 || customer != category_customer {
                return Err(Refusal::InvalidJoin);
            }
            let category = category.to_owned();
            if let Some(version) = publication_version {
                categories.check(
                    &mut self.events,
                    Obligation::PublishLedger(categories.input, version),
                )?;
            }
            Ok((customer, amount, category))
        }
    }

    fn capture(file: File, input: Input, expected: &[u8]) -> Result<Vec<u8>, Refusal> {
        let mut observed = Vec::new();
        file.take(expected.len() as u64 + 1)
            .read_to_end(&mut observed)
            .map_err(|_| Refusal::InputUnavailable(input))?;
        if observed != expected {
            return Err(Refusal::UnapprovedBytes(input));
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
            let input = Input(Role::Categories, 5);
            let expected = b"7,general\n";

            fs::write(&replacement, b"7,business\n").unwrap();
            fs::rename(&replacement, &path).unwrap();
            let captured = capture(first_handle, input, expected).unwrap();
            assert_eq!(captured, expected);
            assert_eq!(fs::read(&path).unwrap(), b"7,business\n");

            fs::write(&alias, b"7,business\n").unwrap();
            assert_eq!(
                capture(second_handle, input, expected),
                Err(Refusal::UnapprovedBytes(input))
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
            Pin::new(Input(role, version), path, contents.as_bytes().to_vec())
        }

        fn fixture(&self, mode: &str) -> Authority {
            Authority {
                orders: self.pin(Role::Orders, 5, "orders.csv", "7,120\n"),
                categories: self.pin(Role::Categories, 5, "categories.csv", "7,general\n"),
                detail_mode: self.pin(Role::DetailMode, 8, "mode", mode),
                use_version: 1,
                ledger_publication_version: 2,
            }
        }
    }

    impl Drop for Sandbox {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn a_selected_use_permission_alone_does_not_authorize_the_initial_capture() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("detail");
        let categories = Input(Role::Categories, 5);
        let capture_categories = Obligation::CaptureCategories(categories);
        authority
            .categories
            .record_authority_decisions(vec![Obligation::UseCategories(categories, 1)]);
        let blocked = execute(Output::Detail, &mut authority, &dest);
        assert_eq!(blocked.result, Err(Refusal::Missing(capture_categories)));
        assert_eq!(
            blocked.events.last(),
            Some(&Event::Check(capture_categories))
        );
        assert!(!blocked.events.contains(&Event::Open(categories)));
        assert!(!dest.exists());
    }

    #[test]
    fn selected_runs_share_the_captured_version_without_reopening_its_source() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let categories = Input(Role::Categories, 5);
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(categories),
            Obligation::UseCategories(categories, 1),
            Obligation::PublishLedger(categories, 2),
        ]);
        let detail = sandbox.path("detail");
        let first = execute(Output::Detail, &mut authority, &detail);
        assert_eq!(first.result, Ok(()));
        assert_eq!(fs::read(&detail).unwrap(), b"7,general,120\n");
        assert_eq!(
            first
                .events
                .iter()
                .filter(|&&event| event == Event::Open(categories))
                .count(),
            1
        );

        let replacement = sandbox.path("replacement.csv");
        fs::write(&replacement, b"7,business\n").unwrap();
        fs::rename(&replacement, sandbox.path("categories.csv")).unwrap();
        authority.categories.record_authority_decisions(vec![
            Obligation::UseCategories(categories, 1),
            Obligation::PublishLedger(categories, 2),
        ]);
        let ledger = sandbox.path("ledger");
        let second = execute(Output::Ledger, &mut authority, &ledger);
        assert_eq!(second.result, Ok(()));
        assert_eq!(fs::read(&ledger).unwrap(), b"general,120\n");
        assert!(!second.events.contains(&Event::Open(categories)));
        assert!(second.events.contains(&Event::Consume(categories)));

        authority.use_version = 2;
        let use_current = Obligation::UseCategories(categories, 2);
        let refused_use = execute(Output::Ledger, &mut authority, &ledger);
        assert_eq!(refused_use.result, Err(Refusal::Missing(use_current)));
        assert!(!refused_use.events.contains(&Event::Consume(categories)));
        assert_eq!(fs::read(&ledger).unwrap(), b"general,120\n");

        authority.ledger_publication_version = 3;
        authority.categories.record_authority_decisions(vec![
            use_current,
            Obligation::PublishLedger(categories, 2),
        ]);
        let publish_current = Obligation::PublishLedger(categories, 3);
        let refused_publication = execute(Output::Ledger, &mut authority, &ledger);
        assert_eq!(
            refused_publication.result,
            Err(Refusal::Missing(publish_current))
        );
        assert!(
            refused_publication
                .events
                .contains(&Event::Consume(categories))
        );
        assert!(
            !refused_publication
                .events
                .contains(&Event::Open(categories))
        );
        assert_eq!(fs::read(&ledger).unwrap(), b"general,120\n");
    }

    #[test]
    fn an_unused_or_unobservable_branch_never_opens_the_protected_input() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("count\n");
        let dest = sandbox.path("report");
        fs::remove_file(sandbox.path("categories.csv")).unwrap();
        let count = execute(Output::Count, &mut authority, &dest);
        assert_eq!(count.result, Ok(()));
        assert_eq!(
            count.events,
            [
                Event::Open(Input(Role::Orders, 5)),
                Event::Captured(Input(Role::Orders, 5)),
                Event::Consume(Input(Role::Orders, 5)),
            ]
        );
        let detail = execute(Output::Detail, &mut authority, &dest);
        assert_eq!(detail.result, Ok(()));
        assert_eq!(
            detail.events,
            [
                Event::Open(Input(Role::DetailMode, 8)),
                Event::Captured(Input(Role::DetailMode, 8)),
                Event::Consume(Input(Role::DetailMode, 8)),
                Event::Consume(Input(Role::Orders, 5)),
            ]
        );

        let opaque_mode = Input(Role::DetailMode, 9);
        authority.detail_mode = sandbox.pin(Role::DetailMode, 9, "mode", "opaque\n");
        let blocked = execute(Output::Detail, &mut authority, &dest);
        assert_eq!(blocked.result, Err(Refusal::UnresolvedDependencies));
        assert_eq!(
            blocked.events,
            [
                Event::Open(opaque_mode),
                Event::Captured(opaque_mode),
                Event::Consume(opaque_mode),
            ]
        );
        assert_eq!(fs::read(&dest).unwrap(), b"1\n");
    }

    #[test]
    fn protected_input_requires_a_role_input_and_policy_specific_permission_before_open() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("detail");
        let categories = Input(Role::Categories, 5);
        let use_categories = Obligation::UseCategories(categories, 1);
        fs::remove_file(sandbox.path("categories.csv")).unwrap();
        for wrong in [
            Obligation::UseCategories(Input(Role::Orders, 5), 1),
            Obligation::UseCategories(Input(Role::Categories, 4), 1),
            Obligation::UseCategories(categories, 0),
            Obligation::PublishLedger(categories, 2),
        ] {
            authority.categories.record_authority_decisions(vec![wrong]);
            let blocked = execute(Output::Detail, &mut authority, &dest);
            assert_eq!(blocked.result, Err(Refusal::Missing(use_categories)));
            assert_eq!(blocked.events.last(), Some(&Event::Check(use_categories)));
            assert!(!blocked.events.contains(&Event::Open(categories)));
            assert!(!dest.exists());
        }
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(categories),
            use_categories,
        ]);
        assert_eq!(
            execute(Output::Detail, &mut authority, &dest).result,
            Err(Refusal::InputUnavailable(categories))
        );
        fs::write(sandbox.path("categories.csv"), b"7,general\n").unwrap();
        let detail = execute(Output::Detail, &mut authority, &dest);
        assert_eq!(detail.result, Ok(()));
        assert!(detail.events.ends_with(&[
            Event::Check(use_categories),
            Event::Check(Obligation::CaptureCategories(categories)),
            Event::Open(categories),
            Event::Captured(categories),
            Event::Consume(categories),
        ]));
        assert_eq!(fs::read(&dest).unwrap(), b"7,general,120\n");
        authority.categories = sandbox.pin(Role::Categories, 6, "categories.csv", "9,business\n");
        let revised = Input(Role::Categories, 6);
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(revised),
            Obligation::UseCategories(revised, 1),
        ]);
        assert_eq!(
            execute(Output::Detail, &mut authority, &dest).result,
            Err(Refusal::InvalidJoin)
        );
        assert_eq!(fs::read(&dest).unwrap(), b"7,general,120\n");
    }

    #[test]
    fn fresh_capture_rejects_retargeted_source_with_an_old_input_version() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("ledger");
        let input = Input(Role::Categories, 5);
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(input),
            Obligation::UseCategories(input, 1),
            Obligation::PublishLedger(input, 2),
        ]);
        assert_eq!(
            execute(Output::Ledger, &mut authority, &dest).result,
            Ok(())
        );
        assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");

        let replacement = sandbox.path("replacement.csv");
        fs::write(&replacement, b"7,business\n").unwrap();
        fs::rename(&replacement, sandbox.path("categories.csv")).unwrap();
        authority.categories = Pin::new(
            input,
            sandbox.path("categories.csv"),
            b"7,general\n".to_vec(),
        );
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(input),
            Obligation::UseCategories(input, 1),
            Obligation::PublishLedger(input, 2),
        ]);
        let blocked = execute(Output::Ledger, &mut authority, &dest);
        assert_eq!(blocked.result, Err(Refusal::UnapprovedBytes(input)));
        assert_eq!(blocked.events.last(), Some(&Event::Open(input)));
        assert!(!blocked.events.contains(&Event::Consume(input)));
        assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");

        authority.categories = sandbox.pin(Role::Categories, 6, "categories.csv", "7,business\n");
        authority.ledger_publication_version = 3;
        let revised = Input(Role::Categories, 6);
        let use_revised = Obligation::UseCategories(revised, 1);
        let publish_revised = Obligation::PublishLedger(revised, 3);
        for wrong in [
            Obligation::PublishLedger(input, 3),
            Obligation::PublishLedger(revised, 2),
            Obligation::PublishLedger(Input(Role::Orders, 6), 3),
        ] {
            authority.categories.record_authority_decisions(vec![
                Obligation::CaptureCategories(revised),
                use_revised,
                wrong,
            ]);
            let blocked = execute(Output::Ledger, &mut authority, &dest);
            assert_eq!(blocked.result, Err(Refusal::Missing(publish_revised)));
            assert!(
                blocked
                    .events
                    .ends_with(&[Event::Consume(revised), Event::Check(publish_revised),])
            );
            assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");
            assert!(!dest.with_added_extension("stage").exists());
        }
        authority
            .categories
            .record_authority_decisions(vec![use_revised, publish_revised]);
        assert_eq!(
            execute(Output::Ledger, &mut authority, &dest).result,
            Ok(())
        );
        assert_eq!(fs::read(&dest).unwrap(), b"business,120\n");
    }

    #[test]
    fn replacing_the_pin_under_the_same_label_requires_a_new_decision() {
        let sandbox = Sandbox::new();
        let mut authority = sandbox.fixture("category\n");
        let dest = sandbox.path("ledger");
        let original = Input(Role::Categories, 5);
        authority.categories.record_authority_decisions(vec![
            Obligation::CaptureCategories(original),
            Obligation::UseCategories(original, 1),
            Obligation::PublishLedger(original, 2),
        ]);
        assert_eq!(
            execute(Output::Ledger, &mut authority, &dest).result,
            Ok(())
        );

        authority.categories = sandbox.pin(Role::Categories, 5, "replacement.csv", "7,business\n");
        let replaced = execute(Output::Ledger, &mut authority, &dest);
        assert_eq!(
            replaced.result,
            Err(Refusal::Missing(Obligation::UseCategories(original, 1)))
        );
        assert!(!replaced.events.contains(&Event::Open(original)));
        assert_eq!(fs::read(&dest).unwrap(), b"general,120\n");
    }
}
