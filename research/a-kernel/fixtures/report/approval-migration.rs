use std::collections::BTreeMap;

const MAX_REVISION: u8 = 2;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
enum Report {
    Schedule,
    Audit,
}

impl Report {
    const ALL: [Self; 2] = [Self::Schedule, Self::Audit];

    fn index(self) -> usize {
        match self {
            Self::Schedule => 0,
            Self::Audit => 1,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Rows {
    Short,
    Full,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Entry {
    rows: Rows,
    revision: u8,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Permit {
    report: Report,
    approved: Entry,
}

#[derive(Clone, Copy, Debug)]
enum Call {
    Read(Report),
    Approve(Report),
    Replace(Report, Rows),
    Export(Report, Permit),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Response {
    Read(Rows),
    Approved(Permit),
    Replaced,
    RevisionLimit,
    Exported(Rows),
    Denied,
}

trait Storage {
    fn get(&self, report: Report) -> Entry;
    fn set(&mut self, report: Report, entry: Entry);
}

#[derive(Clone, Copy)]
struct Old([Entry; 2]);

impl Storage for Old {
    fn get(&self, report: Report) -> Entry {
        self.0[report.index()]
    }

    fn set(&mut self, report: Report, entry: Entry) {
        self.0[report.index()] = entry;
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct New {
    rows: BTreeMap<Report, Rows>,
    revisions: [u8; 2],
}

impl Storage for New {
    fn get(&self, report: Report) -> Entry {
        Entry {
            rows: self.rows[&report],
            revision: self.revisions[report.index()],
        }
    }

    fn set(&mut self, report: Report, entry: Entry) {
        self.rows.insert(report, entry.rows);
        self.revisions[report.index()] = entry.revision;
    }
}

// The change description separates the row data from its approval identity.
fn migrate(old: Old) -> New {
    let rows = Report::ALL
        .into_iter()
        .map(|report| (report, old.get(report).rows))
        .collect();
    New {
        rows,
        revisions: old.0.map(|entry| entry.revision),
    }
}

#[derive(Clone, Copy)]
enum ApprovalRule {
    Revision,
    Contents,
}

fn apply(store: &mut impl Storage, call: Call, rule: ApprovalRule) -> Response {
    match call {
        Call::Read(report) => Response::Read(store.get(report).rows),
        Call::Approve(report) => Response::Approved(Permit {
            report,
            approved: store.get(report),
        }),
        Call::Replace(report, rows) => {
            let previous = store.get(report);
            if previous.revision == MAX_REVISION {
                return Response::RevisionLimit;
            }
            store.set(
                report,
                Entry {
                    rows,
                    revision: previous.revision + 1,
                },
            );
            Response::Replaced
        }
        Call::Export(report, permit) => {
            let entry = store.get(report);
            let same_approval = match rule {
                ApprovalRule::Revision => entry == permit.approved,
                ApprovalRule::Contents => entry.rows == permit.approved.rows,
            };
            if permit.report == report && same_approval {
                Response::Exported(entry.rows)
            } else {
                Response::Denied
            }
        }
    }
}

fn entries() -> impl Iterator<Item = Entry> {
    (0..=MAX_REVISION).flat_map(|revision| {
        [Rows::Short, Rows::Full]
            .into_iter()
            .map(move |rows| Entry { rows, revision })
    })
}

fn calls() -> Vec<Call> {
    let mut calls = Vec::new();
    for report in Report::ALL {
        calls.extend([Call::Read(report), Call::Approve(report)]);
        calls.extend([Rows::Short, Rows::Full].map(|rows| Call::Replace(report, rows)));
        for origin in Report::ALL {
            calls.extend(entries().map(|approved| {
                Call::Export(
                    report,
                    Permit {
                        report: origin,
                        approved,
                    },
                )
            }));
        }
    }
    calls
}

#[test]
fn the_migration_preserves_each_transition_from_each_old_state() {
    let calls = calls();
    let mut checked = 0;
    for schedule in entries() {
        for audit in entries() {
            let old = Old([schedule, audit]);
            let new = migrate(old);
            for &call in &calls {
                let mut old = old;
                let mut new = new.clone();
                assert_eq!(
                    apply(&mut old, call, ApprovalRule::Revision),
                    apply(&mut new, call, ApprovalRule::Revision),
                    "{call:?}"
                );
                assert_eq!(migrate(old), new, "{call:?}");
                checked += 1;
            }
        }
    }
    assert_eq!(checked, 1152);
}

#[test]
fn a_fresh_caller_cannot_distinguish_the_contents_only_regression() {
    for entry in entries() {
        let old = Old([entry; 2]);
        let mut new = migrate(old);
        for report in Report::ALL {
            let Response::Approved(permit) =
                apply(&mut new, Call::Approve(report), ApprovalRule::Contents)
            else {
                panic!("approval was not returned");
            };
            assert_eq!(
                apply(
                    &mut new,
                    Call::Export(report, permit),
                    ApprovalRule::Contents
                ),
                Response::Exported(entry.rows)
            );
        }
    }
}

#[test]
fn a_caller_can_keep_the_same_permit_across_an_aba_migration() {
    let first = Old([Entry {
        rows: Rows::Short,
        revision: 0,
    }; 2]);
    let mut history = first;
    let report = Report::Schedule;
    let Response::Approved(permit) =
        apply(&mut history, Call::Approve(report), ApprovalRule::Revision)
    else {
        panic!("approval was not returned");
    };
    for rows in [Rows::Full, Rows::Short] {
        assert_eq!(
            apply(
                &mut history,
                Call::Replace(report, rows),
                ApprovalRule::Revision
            ),
            Response::Replaced
        );
    }

    let original = migrate(first);
    let mut revised = migrate(history);
    assert_eq!(original.rows, revised.rows);
    assert_ne!(original.revisions, revised.revisions);
    let old_call = Call::Export(report, permit);
    assert_eq!(
        apply(&mut history, old_call, ApprovalRule::Revision),
        Response::Denied
    );
    assert_eq!(
        apply(&mut revised, old_call, ApprovalRule::Revision),
        Response::Denied
    );
    assert_eq!(
        apply(&mut revised, old_call, ApprovalRule::Contents),
        Response::Exported(Rows::Short)
    );

    // Resetting the approval identity during the copy also reactivates the permit.
    let mut reset = New {
        revisions: original.revisions,
        ..revised
    };
    assert_eq!(
        apply(&mut reset, old_call, ApprovalRule::Revision),
        Response::Exported(Rows::Short)
    );
}

// The trait does not confine a mutable receiver to the requested report.
struct CrossWrite(New);

impl Storage for CrossWrite {
    fn get(&self, report: Report) -> Entry {
        self.0.get(report)
    }

    fn set(&mut self, report: Report, entry: Entry) {
        self.0.set(report, entry);
        if report == Report::Schedule {
            self.0.revisions[Report::Audit.index()] = MAX_REVISION;
        }
    }
}

#[test]
fn a_matching_local_update_can_revoke_another_reports_permit() {
    let mut old = Old([Entry {
        rows: Rows::Short,
        revision: 0,
    }; 2]);
    let mut new = CrossWrite(migrate(old));
    let Response::Approved(permit) = apply(
        &mut old,
        Call::Approve(Report::Audit),
        ApprovalRule::Revision,
    ) else {
        panic!("approval was not returned");
    };

    let edit = Call::Replace(Report::Schedule, Rows::Full);
    assert_eq!(
        apply(&mut old, edit, ApprovalRule::Revision),
        Response::Replaced
    );
    assert_eq!(
        apply(&mut new, edit, ApprovalRule::Revision),
        Response::Replaced
    );
    assert_eq!(old.get(Report::Schedule), new.get(Report::Schedule));
    assert_ne!(migrate(old), new.0);

    let use_existing = Call::Export(Report::Audit, permit);
    assert_eq!(
        apply(&mut old, use_existing, ApprovalRule::Revision),
        Response::Exported(Rows::Short)
    );
    assert_eq!(
        apply(&mut new, use_existing, ApprovalRule::Revision),
        Response::Denied
    );
}

mod sequential_approvals {
    use std::collections::BTreeSet;

    #[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
    enum Edit {
        Retention,
        Archive,
        Preview,
        Renderer,
    }

    use Edit::{Archive, Preview, Renderer, Retention};

    #[derive(Clone, Copy)]
    struct Grant {
        edit: Edit,
        owner: &'static str,
        requires_old: &'static [Edit],
    }

    const GRANTS: [Grant; 4] = [
        Grant {
            edit: Retention,
            owner: "records",
            requires_old: &[Archive],
        },
        Grant {
            edit: Archive,
            owner: "archive",
            requires_old: &[Retention, Preview],
        },
        Grant {
            edit: Preview,
            owner: "preview",
            requires_old: &[Archive, Renderer],
        },
        Grant {
            edit: Renderer,
            owner: "renderer",
            requires_old: &[Preview],
        },
    ];

    fn can_apply(grant: Grant, applied: &BTreeSet<Edit>) -> bool {
        grant
            .requires_old
            .iter()
            .all(|edit| !applied.contains(edit))
    }

    fn has_order(grants: &[Grant], applied: BTreeSet<Edit>) -> bool {
        applied.len() == grants.len()
            || grants.iter().copied().any(|grant| {
                if applied.contains(&grant.edit) || !can_apply(grant, &applied) {
                    return false;
                }
                let mut next = applied.clone();
                next.insert(grant.edit);
                has_order(grants, next)
            })
    }

    fn after_broader_approvals(grants: [Grant; 4], owners: &[&str]) -> [Grant; 4] {
        grants.map(|mut grant| {
            if owners.contains(&grant.owner) {
                grant.requires_old = &[];
            }
            grant
        })
    }

    #[test]
    fn an_independently_approved_edit_can_invalidate_another_grant() {
        assert!(
            GRANTS
                .iter()
                .all(|&grant| can_apply(grant, &BTreeSet::new()))
        );
        assert!(!has_order(&GRANTS[..2], BTreeSet::new()));

        let archive_updated = BTreeSet::from([Archive]);
        assert!(!can_apply(GRANTS[0], &archive_updated));
        assert!(!can_apply(GRANTS[2], &archive_updated));
        assert!(can_apply(GRANTS[3], &archive_updated));
    }

    #[test]
    fn one_cyclic_group_can_need_decisions_from_multiple_owners() {
        for grant in GRANTS {
            let revised = after_broader_approvals(GRANTS, &[grant.owner]);
            assert!(!has_order(&revised, BTreeSet::new()), "{}", grant.owner);
        }
        let mut feasible_pairs = Vec::new();
        for (index, first) in GRANTS.iter().enumerate() {
            for second in &GRANTS[index + 1..] {
                let owners = [first.owner, second.owner];
                let revised = after_broader_approvals(GRANTS, &owners);
                if has_order(&revised, BTreeSet::new()) {
                    feasible_pairs.push(owners);
                }
            }
        }
        assert_eq!(
            feasible_pairs,
            [
                ["records", "preview"],
                ["archive", "preview"],
                ["archive", "renderer"],
            ],
        );

        let mut shared_owner = GRANTS;
        shared_owner[2].owner = "archive";
        assert!(has_order(
            &after_broader_approvals(shared_owner, &["archive"]),
            BTreeSet::new(),
        ));
    }
}
