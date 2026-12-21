mod kernel {
    use std::collections::BTreeMap;

    #[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
    pub enum Output {
        Count,
        Detail,
        Ledger,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Mode {
        CountOnly,
        ByCategory,
        Opaque,
    }

    pub struct Inputs {
        pub order_version: u32,
        pub order_customer: u32,
        pub amount: i32,
        pub category_version: u32,
        pub category_customer: u32,
        pub category: &'static str,
        pub mode_version: u32,
        pub mode: Mode,
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Input {
        Orders(u32),
        Categories(u32),
        DetailMode(u32),
    }

    pub struct Policy {
        pub use_version: u32,
        pub ledger_publication_version: u32,
    }

    // The supplied proofs stand for facts attested by the authority outside this model.
    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Obligation {
        UseCategories(Input, u32),
        PublishLedger(Input, u32),
    }

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    pub enum Event {
        Check(Obligation),
        Read(Input),
    }

    #[derive(Debug, Eq, PartialEq)]
    pub enum Refusal {
        Missing(Obligation),
        InvalidJoin,
        UnresolvedDependencies,
    }

    #[derive(Debug, Eq, PartialEq)]
    pub enum Artifact {
        Count(u32),
        Ledger(i32, &'static str),
        InternalDetail(u32, i32, &'static str),
    }

    pub struct Run {
        pub events: Vec<Event>,
        pub result: Result<(), Refusal>,
    }

    pub fn execute(
        output: Output,
        inputs: &Inputs,
        policy: &Policy,
        proofs: &[Obligation],
        visible: &mut BTreeMap<Output, Artifact>,
    ) -> Run {
        let mut evaluation = Evaluation {
            inputs,
            policy,
            proofs,
            events: Vec::new(),
        };
        let result = evaluation.build(output).and_then(|artifact| {
            evaluation.authorize_publication(output)?;
            visible.insert(output, artifact);
            Ok(())
        });
        Run {
            events: evaluation.events,
            result,
        }
    }

    struct Evaluation<'a> {
        inputs: &'a Inputs,
        policy: &'a Policy,
        proofs: &'a [Obligation],
        events: Vec<Event>,
    }

    impl Evaluation<'_> {
        fn build(&mut self, output: Output) -> Result<Artifact, Refusal> {
            Ok(match output {
                Output::Count => self.count(),
                Output::Ledger => {
                    let (_, amount, category) = self.ledger()?;
                    Artifact::Ledger(amount, category)
                }
                Output::Detail => {
                    self.events
                        .push(Event::Read(Input::DetailMode(self.inputs.mode_version)));
                    match self.inputs.mode {
                        Mode::CountOnly => self.count(),
                        Mode::ByCategory => {
                            let (customer, amount, category) = self.ledger()?;
                            Artifact::InternalDetail(customer, amount, category)
                        }
                        Mode::Opaque => return Err(Refusal::UnresolvedDependencies),
                    }
                }
            })
        }

        fn count(&mut self) -> Artifact {
            self.read_order();
            Artifact::Count(1)
        }

        fn read_order(&mut self) -> (u32, i32) {
            self.events
                .push(Event::Read(Input::Orders(self.inputs.order_version)));
            (self.inputs.order_customer, self.inputs.amount)
        }

        fn ledger(&mut self) -> Result<(u32, i32, &'static str), Refusal> {
            let (customer, amount) = self.read_order();
            let (category_customer, category) = self.read_category()?;
            if amount < 0 || customer != category_customer {
                return Err(Refusal::InvalidJoin);
            }
            Ok((customer, amount, category))
        }

        fn read_category(&mut self) -> Result<(u32, &'static str), Refusal> {
            let categories = Input::Categories(self.inputs.category_version);
            self.check(Obligation::UseCategories(
                categories,
                self.policy.use_version,
            ))?;
            self.events.push(Event::Read(categories));
            Ok((self.inputs.category_customer, self.inputs.category))
        }

        fn authorize_publication(&mut self, output: Output) -> Result<(), Refusal> {
            if output == Output::Ledger {
                let categories = self.events.iter().find_map(|event| match event {
                    Event::Read(input @ Input::Categories(_)) => Some(*input),
                    _ => None,
                });
                self.check(Obligation::PublishLedger(
                    categories.ok_or(Refusal::UnresolvedDependencies)?,
                    self.policy.ledger_publication_version,
                ))?;
            }
            Ok(())
        }

        fn check(&mut self, obligation: Obligation) -> Result<(), Refusal> {
            self.events.push(Event::Check(obligation));
            if self.proofs.contains(&obligation) {
                Ok(())
            } else {
                Err(Refusal::Missing(obligation))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::kernel::*;
    use std::collections::BTreeMap;

    const POLICY: Policy = Policy {
        use_version: 1,
        ledger_publication_version: 2,
    };

    fn fixture(mode: Mode) -> Inputs {
        Inputs {
            order_version: 5,
            order_customer: 7,
            amount: 120,
            category_version: 5,
            category_customer: 7,
            category: "general",
            mode_version: 8,
            mode,
        }
    }

    #[test]
    fn switching_the_detail_mode_derives_different_dependencies() {
        let mut inputs = fixture(Mode::CountOnly);
        let mut visible = BTreeMap::new();
        let count = execute(Output::Count, &inputs, &POLICY, &[], &mut visible);
        assert_eq!(count.result, Ok(()));
        assert_eq!(count.events, [Event::Read(Input::Orders(5))]);
        let detail = execute(Output::Detail, &inputs, &POLICY, &[], &mut visible);
        assert_eq!(detail.result, Ok(()));
        assert_eq!(
            detail.events,
            [
                Event::Read(Input::DetailMode(8)),
                Event::Read(Input::Orders(5))
            ]
        );

        inputs.mode_version = 9;
        inputs.mode = Mode::ByCategory;
        let use_categories = Obligation::UseCategories(Input::Categories(5), 1);
        let detail = execute(
            Output::Detail,
            &inputs,
            &POLICY,
            &[use_categories],
            &mut visible,
        );
        assert_eq!(detail.result, Ok(()));
        assert_eq!(
            detail.events,
            [
                Event::Read(Input::DetailMode(9)),
                Event::Read(Input::Orders(5)),
                Event::Check(use_categories),
                Event::Read(Input::Categories(5)),
            ]
        );
        assert_eq!(
            visible,
            BTreeMap::from([
                (Output::Count, Artifact::Count(1)),
                (Output::Detail, Artifact::InternalDetail(7, 120, "general")),
            ])
        );
        inputs.category_customer = 9;
        inputs.category_version = 6;
        let use_new_categories = Obligation::UseCategories(Input::Categories(6), 1);
        let incompatible = execute(
            Output::Detail,
            &inputs,
            &POLICY,
            &[use_new_categories],
            &mut visible,
        );
        assert_eq!(incompatible.result, Err(Refusal::InvalidJoin));
        assert_eq!(
            visible[&Output::Detail],
            Artifact::InternalDetail(7, 120, "general")
        );
    }

    #[test]
    fn wrong_scope_or_version_prevents_the_read_itself() {
        let inputs = fixture(Mode::ByCategory);
        let required = Obligation::UseCategories(Input::Categories(5), 1);
        for proof in [
            Obligation::UseCategories(Input::Orders(5), 1),
            Obligation::UseCategories(Input::Categories(4), 1),
            Obligation::UseCategories(Input::Categories(5), 0),
            Obligation::PublishLedger(Input::Categories(5), 2),
        ] {
            let mut visible = BTreeMap::new();
            let run = execute(Output::Detail, &inputs, &POLICY, &[proof], &mut visible);
            assert_eq!(run.result, Err(Refusal::Missing(required)));
            assert_eq!(
                run.events,
                [
                    Event::Read(Input::DetailMode(8)),
                    Event::Read(Input::Orders(5)),
                    Event::Check(required),
                ]
            );
            assert!(visible.is_empty());
        }
    }

    #[test]
    fn ledger_publication_checks_observed_version_and_retains_last_publication() {
        let mut inputs = fixture(Mode::ByCategory);
        let mut visible = BTreeMap::new();
        let initial = [
            Obligation::UseCategories(Input::Categories(5), 1),
            Obligation::PublishLedger(Input::Categories(5), 2),
        ];
        let first = execute(Output::Ledger, &inputs, &POLICY, &initial, &mut visible);
        assert_eq!(first.result, Ok(()));
        assert_eq!(visible[&Output::Ledger], Artifact::Ledger(120, "general"));

        inputs.category_version = 6;
        inputs.category = "business";
        let use_new = Obligation::UseCategories(Input::Categories(6), 1);
        let expected = Obligation::PublishLedger(Input::Categories(6), 3);
        let new_policy = Policy {
            ledger_publication_version: 3,
            ..POLICY
        };
        for proof in [
            Obligation::PublishLedger(Input::Categories(5), 3),
            Obligation::PublishLedger(Input::Categories(6), 2),
            Obligation::PublishLedger(Input::Orders(6), 3),
        ] {
            let refused = execute(
                Output::Ledger,
                &inputs,
                &new_policy,
                &[use_new, proof],
                &mut visible,
            );
            assert_eq!(refused.result, Err(Refusal::Missing(expected)));
            assert_eq!(
                refused.events,
                [
                    Event::Read(Input::Orders(5)),
                    Event::Check(use_new),
                    Event::Read(Input::Categories(6)),
                    Event::Check(expected),
                ]
            );
            assert_eq!(visible[&Output::Ledger], Artifact::Ledger(120, "general"));
        }
        let approved = execute(
            Output::Ledger,
            &inputs,
            &new_policy,
            &[use_new, expected],
            &mut visible,
        );
        assert_eq!(approved.result, Ok(()));
        assert_eq!(visible[&Output::Ledger], Artifact::Ledger(120, "business"));
    }

    #[test]
    fn an_unbounded_branch_remains_unresolved_without_reading_the_opaque_input() {
        let mut visible = BTreeMap::new();
        let run = execute(
            Output::Detail,
            &fixture(Mode::Opaque),
            &POLICY,
            &[],
            &mut visible,
        );
        assert_eq!(run.result, Err(Refusal::UnresolvedDependencies));
        assert_eq!(run.events, [Event::Read(Input::DetailMode(8))]);
        assert!(visible.is_empty());
    }
}
