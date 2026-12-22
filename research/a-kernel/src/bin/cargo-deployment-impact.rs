use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet, HashSet, VecDeque},
    env,
    error::Error,
    fs::File,
    io::{self, BufReader},
    path::Path,
    process::ExitCode,
};

const USAGE: &str = "usage: cargo-deployment-impact BEFORE.json AFTER.json DEPENDENCY";

type Metadata = BTreeMap<String, Value>;

#[derive(Deserialize)]
struct UnitGraph {
    version: u64,
    units: Vec<Unit>,
    roots: Vec<usize>,
}

#[derive(Deserialize)]
struct Unit {
    features: BTreeSet<String>,
    dependencies: Vec<Dependency>,
    #[serde(flatten)]
    metadata: Metadata,
}

#[derive(Deserialize)]
struct Dependency {
    index: usize,
    extern_crate_name: String,
    #[serde(flatten)]
    metadata: Metadata,
}

#[derive(Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Change {
    Features {
        path: Vec<String>,
        before: BTreeSet<String>,
        after: BTreeSet<String>,
    },
    UnitMetadata {
        path: Vec<String>,
        fields: Vec<String>,
    },
    DependencyMetadata {
        path: Vec<String>,
        fields: Vec<String>,
    },
    AddedDependency {
        path: Vec<String>,
    },
    RemovedDependency {
        path: Vec<String>,
    },
}

impl UnitGraph {
    fn read(path: &Path) -> Result<Self, Box<dyn Error>> {
        let graph: Self = serde_json::from_reader(BufReader::new(File::open(path)?))?;
        if graph.version != 1 {
            return Err(format!(
                "{}: unsupported unit graph version {}",
                path.display(),
                graph.version
            )
            .into());
        }
        if !matches!(graph.roots.as_slice(), [root] if *root < graph.units.len()) {
            return Err(format!("{}: expected one valid build root", path.display()).into());
        }
        for unit in &graph.units {
            if unit
                .dependencies
                .iter()
                .any(|dep| dep.index >= graph.units.len())
            {
                return Err(format!("{}: invalid dependency index", path.display()).into());
            }
        }
        Ok(graph)
    }

    fn root(&self) -> &Unit {
        &self.units[self.roots[0]]
    }
}

impl Unit {
    fn dependencies_by_name(&self) -> Result<BTreeMap<&str, &Dependency>, Box<dyn Error>> {
        let mut by_name = BTreeMap::new();
        for dependency in &self.dependencies {
            let name = dependency.extern_crate_name.as_str();
            if by_name.insert(name, dependency).is_some() {
                return Err(format!("ambiguous dependency name {name} in one build unit").into());
            }
        }
        Ok(by_name)
    }
}

fn changed_fields(before: &Metadata, after: &Metadata) -> Vec<String> {
    before
        .keys()
        .chain(after.keys())
        .filter(|key| before.get(*key) != after.get(*key))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .cloned()
        .collect()
}

fn compare(
    before: &UnitGraph,
    after: &UnitGraph,
    dependency: &str,
) -> Result<Vec<Change>, Box<dyn Error>> {
    let before_deps = before.root().dependencies_by_name()?;
    let after_deps = after.root().dependencies_by_name()?;
    let mut queue = VecDeque::from([(
        before_deps.get(dependency).copied(),
        after_deps.get(dependency).copied(),
        vec![dependency.to_owned()],
    )]);
    if matches!(queue.front(), Some((None, None, _))) {
        return Err(format!("build roots do not link dependency {dependency}").into());
    }

    let mut changes = Vec::new();
    let mut compared = HashSet::new();
    while let Some((left, right, path)) = queue.pop_front() {
        let (left, right) = match (left, right) {
            (Some(left), Some(right)) => (left, right),
            (Some(_), None) => {
                changes.push(Change::RemovedDependency { path });
                continue;
            }
            (None, Some(_)) => {
                changes.push(Change::AddedDependency { path });
                continue;
            }
            (None, None) => unreachable!("each enqueued edge occurs in at least one graph"),
        };
        let fields = changed_fields(&left.metadata, &right.metadata);
        if !fields.is_empty() {
            changes.push(Change::DependencyMetadata {
                path: path.clone(),
                fields,
            });
        }

        // Edges are compared even when several imports reach the same pair of units.
        if !compared.insert((left.index, right.index)) {
            continue;
        }
        let left = &before.units[left.index];
        let right = &after.units[right.index];
        if left.features != right.features {
            changes.push(Change::Features {
                path: path.clone(),
                before: left.features.clone(),
                after: right.features.clone(),
            });
        }
        let fields = changed_fields(&left.metadata, &right.metadata);
        if !fields.is_empty() {
            changes.push(Change::UnitMetadata {
                path: path.clone(),
                fields,
            });
        }

        let left_deps = left.dependencies_by_name()?;
        let right_deps = right.dependencies_by_name()?;
        for name in left_deps
            .keys()
            .chain(right_deps.keys())
            .collect::<BTreeSet<_>>()
        {
            let mut next_path = path.clone();
            next_path.push((*name).to_owned());
            queue.push_back((
                left_deps.get(name).copied(),
                right_deps.get(name).copied(),
                next_path,
            ));
        }
    }
    Ok(changes)
}

fn run() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [before, after, dependency] = args.as_slice() else {
        return Err(USAGE.into());
    };
    let dependency = dependency.to_str().ok_or(USAGE)?;
    let before = UnitGraph::read(Path::new(before))?;
    let after = UnitGraph::read(Path::new(after))?;
    let changes = compare(&before, &after, dependency)?;
    serde_json::to_writer_pretty(io::stdout().lock(), &changes)?;
    println!();
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn graph(units: Value, root: usize) -> UnitGraph {
        serde_json::from_value(json!({ "version": 1, "units": units, "roots": [root] })).unwrap()
    }

    #[test]
    fn reports_the_selected_unit_even_when_another_role_has_different_features() {
        let before = graph(
            json!([
                {"features": [], "dependencies": [
                    {"index": 1, "extern_crate_name": "reader"},
                    {"index": 2, "extern_crate_name": "build_script_build"}
                ]},
                {"features": [], "dependencies": []},
                {"features": ["compact"], "dependencies": []}
            ]),
            0,
        );
        let after = graph(
            json!([
                {"features": ["new-host-feature"], "dependencies": []},
                {"features": [], "dependencies": [
                    {"index": 2, "extern_crate_name": "reader"},
                    {"index": 0, "extern_crate_name": "build_script_build"}
                ]},
                {"features": [], "dependencies": []},
            ]),
            1,
        );
        assert!(compare(&before, &after, "reader").unwrap().is_empty());
    }

    #[test]
    fn reports_an_optional_dependency_appearing_under_the_anchor() {
        let before = graph(
            json!([
                {"features": [], "dependencies": [{"index": 1, "extern_crate_name": "reader"}]},
                {"features": [], "dependencies": []}
            ]),
            0,
        );
        let after = graph(
            json!([
                {"features": [], "dependencies": [{"index": 1, "extern_crate_name": "reader"}]},
                {"features": [], "dependencies": [{"index": 2, "extern_crate_name": "engine"}]},
                {"features": [], "dependencies": []}
            ]),
            0,
        );
        let added = compare(&before, &after, "reader").unwrap();
        let removed = compare(&after, &before, "reader").unwrap();
        assert!(
            matches!(added.as_slice(), [Change::AddedDependency { path }] if path == &["reader", "engine"])
        );
        assert!(
            matches!(removed.as_slice(), [Change::RemovedDependency { path }] if path == &["reader", "engine"])
        );
    }
}
