#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Row {
    id: usize,
    cost: u8,
    caption: &'static str,
}

fn rows(costs: &[u8]) -> Vec<Row> {
    costs
        .iter()
        .enumerate()
        .map(|(id, &cost)| Row {
            id,
            cost,
            caption: "approved",
        })
        .collect()
}

// Ordinary production rule before and after the bound change.
fn page(input: &[Row], maximum: u8, width: usize) -> Vec<Row> {
    input
        .iter()
        .filter(|row| row.cost <= maximum)
        .take(width)
        .copied()
        .collect()
}

struct PageEvidence {
    maximum: u8,
    width: usize,
    rows: Vec<Row>,
}

impl PageEvidence {
    fn capture(ordered_input: &[Row], maximum: u8, width: usize) -> Self {
        let mut preceding_by_cost = [0usize; 256];
        let mut rows = Vec::new();
        for &row in ordered_input {
            if row.cost > maximum {
                continue;
            }
            let cost = usize::from(row.cost);
            // The row has the fewest competitors at the lowest bound that includes it.
            let preceding = preceding_by_cost[..=cost].iter().sum::<usize>();
            if preceding < width {
                rows.push(row);
            }
            preceding_by_cost[cost] += 1;
        }
        Self {
            maximum,
            width,
            rows,
        }
    }

    fn expected(&self, tightened_maximum: u8) -> Option<Vec<Row>> {
        if tightened_maximum > self.maximum {
            return None;
        }
        Some(page(&self.rows, tightened_maximum, self.width))
    }
}

#[test]
fn an_old_page_cannot_determine_backfill_after_tightening() {
    let backfilled = rows(&[5, 2, 3]);
    let no_backfill = rows(&[5, 2, 4]);
    let old = 5;
    let new = 3;
    let width = 2;

    assert_eq!(
        page(&backfilled, old, width),
        page(&no_backfill, old, width)
    );
    assert_eq!(
        page(&backfilled, old, usize::MAX).len(),
        page(&no_backfill, old, usize::MAX).len()
    );
    assert_eq!(page(&backfilled, new, width), backfilled[1..]);
    assert_eq!(page(&no_backfill, new, width), no_backfill[1..2]);
    assert_eq!(page(&backfilled, new, usize::MAX).len(), 2);
    assert_eq!(page(&no_backfill, new, usize::MAX).len(), 1);

    // Candidate output shape does not tell whether another old row was hidden.
    for input in [backfilled, no_backfill] {
        let evidence = PageEvidence::capture(&input, old, width);
        assert_eq!(evidence.expected(new), Some(page(&input, new, width)));
    }
}

#[test]
fn evidence_is_the_exact_union_of_rows_visible_under_supported_bounds() {
    for length in 0..=5 {
        for mut encoded in 0..3usize.pow(length) {
            let costs: Vec<_> = (0..length)
                .map(|_| {
                    let cost = (encoded % 3) as u8;
                    encoded /= 3;
                    cost
                })
                .collect();
            let input = rows(&costs);
            for width in 0..=input.len() + 1 {
                for maximum in 0..=2 {
                    let evidence = PageEvidence::capture(&input, maximum, width);
                    let mut visible = vec![false; input.len()];
                    for tightened in 0..=maximum {
                        let ordinary = page(&input, tightened, width);
                        assert_eq!(evidence.expected(tightened).as_ref(), Some(&ordinary));
                        let narrowed: Vec<_> = evidence
                            .rows
                            .iter()
                            .filter(|row| row.cost <= tightened)
                            .copied()
                            .collect();
                        assert_eq!(
                            narrowed,
                            PageEvidence::capture(&input, tightened, width).rows
                        );
                        for row in ordinary {
                            visible[row.id] = true;
                        }
                    }
                    let union: Vec<_> = input
                        .iter()
                        .filter(|row| visible[row.id])
                        .copied()
                        .collect();
                    assert_eq!(evidence.rows, union);
                }
            }
        }
    }
}

#[test]
fn descending_cost_blocks_attain_the_bound() {
    let input = rows(&[2, 2, 1, 1, 0, 0]);
    let width = 2;
    let evidence = PageEvidence::capture(&input, 2, width);
    assert_eq!(evidence.rows.len(), width * 3);
    assert_eq!(evidence.expected(3), None);
}

#[test]
fn the_same_change_supplies_expectations_without_approving_other_drift() {
    let cases = [rows(&[5, 2, 3]), rows(&[5, 2, 4]), rows(&[3, 1, 2])];
    let old = 5;
    for input in cases {
        let evidence = PageEvidence::capture(&input, old, 2);
        for approved in [3, 2] {
            let expected = evidence.expected(approved).unwrap();
            let candidate = page(&input, approved, 2);
            assert_eq!(expected, candidate);

            let mut drifted = candidate;
            drifted[0].caption = "unexpected";
            assert_eq!(
                drifted
                    .iter()
                    .map(|row| (row.id, row.cost))
                    .collect::<Vec<_>>(),
                expected
                    .iter()
                    .map(|row| (row.id, row.cost))
                    .collect::<Vec<_>>(),
            );
            assert_ne!(expected, drifted);
        }
    }
}
