mod wire;
pub(super) use wire::{SchemaItem, SchemaLookupError, node_guide};

use super::{
    Apply, Build, Describe, InspectCHeader, Nodes, Review, VerificationRequest,
    case_alias::Alias,
    delivery::{ConfirmPreflight, Deliver},
    overview::Overview,
    request_shape,
};
use crate::native;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{ffi::OsStr, sync::OnceLock};

macro_rules! tool_names {
    ($($tool:ident => $name:literal),+ $(,)?) => {
        #[derive(Clone, Copy, Eq, PartialEq)]
        pub(super) enum Tool {
            $($tool),+
        }

        impl Tool {
            const ALL: &[Self] = &[$(Self::$tool),+];

            pub(super) fn from_name(name: &str) -> Option<Self> {
                match name {
                    $($name => Some(Self::$tool),)+
                    _ => None,
                }
            }

            fn name(self) -> &'static str {
                match self {
                    $(Self::$tool => $name),+
                }
            }
        }
    };
}

tool_names! {
    Overview => "overview",
    Nodes => "nodes",
    Describe => "describe",
    Apply => "apply",
    Build => "build",
    Verify => "verify",
    Deliver => "deliver",
    Recover => "recover",
    Review => "review",
    InspectCHeader => "inspect_c_header",
    AliasCExport => "alias_c_export",
}

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Catalog {
    #[default]
    Compact,
    Full,
}

impl Catalog {
    pub(crate) fn flag(value: &OsStr) -> Option<Self> {
        if value == "--full" {
            Some(Self::Full)
        } else if value == "--compact" {
            Some(Self::Compact)
        } else {
            None
        }
    }
}

pub(crate) fn tools(catalog: Catalog) -> &'static Value {
    static COMPACT: OnceLock<Value> = OnceLock::new();
    static FULL: OnceLock<Value> = OnceLock::new();
    match catalog {
        Catalog::Compact => &COMPACT,
        Catalog::Full => &FULL,
    }
    .get_or_init(|| build_tools(catalog))
}

fn build_tools(catalog: Catalog) -> Value {
    Value::Array(
        Tool::ALL
            .iter()
            .map(|&tool| definition(tool, catalog))
            .collect(),
    )
}

fn definition(kind: Tool, catalog: Catalog) -> Value {
    let name = kind.name();
    let mut tool = match kind {
        Tool::Overview => typed_tool::<Overview>(
            name,
            "Get revision, entry, and root summaries. In a continuing MCP connection, use refresh:true to open the latest saved graph after discarding any held draft. Use names for exact function matches with parameter names and types, or a module name or ID to list its functions. Use view:module_pin with module to hash its saved dependency closure. Use view:predicate_pin with a public Boolean function ID to pin a portable postcondition. Use view:entry_contract to see the CLI signature. Use view:result_completion with a module for a ready-to-send construction or only its unresolved obligations. With view:public_api (SPG functions) or view:public_c_api (C symbols) and a selector, get signatures and relevant saved requirements; public_api includes declared file policies when present. Use case:{inputs,expected_result} to check supplied scalar values or case:{from_requirement} to reuse a saved example by ID. With case_decision:true, get a unique match or the reason selection is blocked across the entire selected scope. For file constraints use view:public_api and for_call:{allowed_file_effects} to check the entire selector directly. Add parameters or returns only when the requested signature matters. Use for_call.when to set known Boolean inputs by argument position or role. Add require_retained:true inside for_call when a retained guarantee is required. It selects by both the declared permission and its current verification, returns file_contract and module_name, or reports a pending contract. Permissions allow read/write on any path or on a zero-based path argument or its declared role ID; [] allows neither. Use nodes to inspect details. Use include_file_effects:true for reachable file reads/writes, or include_file_paths:true for path argument origins. file_effect:read or write filters functions. For body details use nodes for specific IDs or a targeted subtree. Use include_nodes:true only when you need complete bodies for the selected roots (up to 12 KiB of node data per page). Set include_node_guide:true if you need node shapes. Use a positive next_after to continue; null ends pagination. next_id is allocated by the first insert of an apply on this revision.",
            true,
        ),
        Tool::Nodes => typed_tool::<Nodes>(
            name,
            "Read nodes by ID or within a subtree. Use subtree with matching:{name:...} for a named declaration or matching:{literal:...} for an exact scalar literal. Matches include the parent within the subtree. Use max_depth:2 to inspect the function outline, or incoming_to with incoming_context:true to trace a binding. Use incoming_kind:requirement to read requirements without paging through callers. For requirement metadata without file or byte fixture contents use file_sizes_only:true. Use subtrees for several roots. A subtree page has at most 128 nodes; continue with next_after.",
            true,
        ),
        Tool::Describe => typed_tool::<Describe>(
            name,
            "Read the node guide, a reference section, or a schema. Set reference to a filename or a filename#section link from the guide. Use edit for an individual edit and kind for an individual node. For a tool, describe its advertised compact schema on a compact connection, or set detail:full for all definitions.",
            true,
        ),
        Tool::Apply => typed_tool::<Apply>(
            name,
            "Validate and commit ordered edits atomically against a revision. For library changes, call_policy checks a literal at zero-based argument of every prior call to function, with optional exceptions by caller ID. Returns checked_calls, rejects changed call sites and unknown values. To change a caller-specific literal, change_call_argument {caller,callee,parameter,from,to} checks all direct calls in the caller and replaces their matching arguments together. Select functions by unique name or ID and parameters within the callee. Use derive_example with from_requirement to copy saved inputs and the expected result. Specify inputs such as [{from_input:0},3] or expected_result to change them. Use export_function {module,function} to add a public SPG function to a module without replacing its member list. Use enforce_file_policy {requirement} to route file operations or their call arguments to the unique role in a saved policy. Use bind_file_paths {requirements} or {definition} to define direct file path holes so they follow later policy changes. implement_delegation {requirement} fills public wrappers or refreshes unchanged file reports from a saved contract. Use complete_pinned_result {module} to construct all public result Holes from retained conditions, or {requirement} to select one condition. Select a retained keeps_fields requirement to derive all exception fields from pinned equalities and preserve the rest of its input record. For a field projection, set inherit_examples:true to copy retained examples that already specify that field to the wrappers. Use expose_return_details to publish existing parameter and local values in a record while preserving the old scalar API. Place complete_call {function,library} last, alone or after retained examples or proofs for that function. It completes an empty result or updates pure forwarding to the unique export satisfying affected checks. With a retained result proof, complete_call can replace a byte update or build an empty traversal with byte_fold:true. Use implement_byte_fold {function,update} for a chosen pure update. When passing exports disagree, the diagnostic can show a native-confirmed input and each candidate's result. equivalent_results means their returns were proven identical. Prepend the approved result as a retained example to save it and complete the call atomically. To let Kernel query an approved prior scalar C implementation, set native_oracle {file,header,sha256,export}. It retains distinguishing observations only when one candidate is verified and committed. For a known affine i32 rule, complete_affine {function} derives the unique wrapping expression from retained examples. An underdetermined result gives an independent input and how many observations are still needed. Supply the approved result for that input as a retained example before the completion edit. With reference_commit, it derives the inputs from the approved pure implementation and requires all-input result equivalence. As a sole edit, complete_dispatch {function,library,flag} uses a Boolean parameter and retained examples to select both branch implementations. Use implement_file_fold {function,update,initial,max_buffer_bytes} for one stateful file scan. Use implement_file_reductions {function,reducers,max_buffer_bytes} for independent updates, each with field, initial and update. Set verify:true to check saved examples. With repair_from_base:true, try to restore an unchanged retained function example from the committed graph before publishing ordinary edits. With reuse:true, unchanged native observations and approved proofs can be reused from this session. For two branches with only i32, bool or size literal changes, sole edit {op:merge_literals,base:common.spg.json,incoming:branch.spg.json} checks both sides and saved native conditions before commit. Given an earlier passing project snapshot, sole edit {op:repair_from_snapshot,reference:filename.spg.json} trials changed expressions reachable from the failed examples and restores a unique passing one. On ambiguity, inspect candidate IDs and any distinguishing_example before choosing the intended result. As a sole edit, restore_result_fields {requirement,reference_commit} restores a unique prior record field association per failing function and checks retained proofs and native examples. As the sole edit, {op:repair_literal} fits one integer literal in the sole failing function, requires one location and one value, and verifies every saved native condition before committing. Use bind_c_argument {symbol,variant,argument,value} to publish a C wrapper that fixes one zero-based i32/u32 parameter and keeps the original export. Encode u32 values by their signed i32 bit pattern. Set inherit_examples:true to copy matching retained cases into the new C boundary. inherit_c_examples {id} copies retained examples from a C export's implementation. from_export selects another committed export of the same function and matching C slots. For a retained C pipeline, plan_c_byte_pipeline {symbol,views,statement,example_source:{commit,entry}} prepares revised examples and a Hole. Set isolate_as to a new module function name to keep a shared implementation for other callers. Use it alone in apply and approve the plan before implementing it. Use op: insert {node}, replace {id,node}, remove {id}, set_entry {entry}, set_requirement_retained {id,retained}, extract_parameter {function,literal,name} to lift one i32, bool or size constant and update all graph callers. Use describe with edit:propagate_parameter to add an argument flow or edit:enforce_call_contracts to repair saved call contracts. For public APIs introduce_variant {function,literal,name,variant,caller_modules} keeps the old signature, exports the new function, and migrates calls in the listed modules. Set retain_delegation to the requirement statement to enforce forwarding in future revisions. A single introduce_variant edit returns verified_migration: the Kernel checks the final graph against the base, including delegation, all prior call arguments and defaults, and unchanged nodes. For a batch request the same check with public_migration containing the five migration fields. For introduce_variant select function by ID or {module,name}, and modules by ID or exact name. Both operations accept literal:{value:3} (also accepts bool or {size:N}) to select a unique occurrence in the function, or a literal node ID. Insert allocates the next ID and allows forward references. Extraction consumes one parameter ID plus one ID per affected call. Each contained node has one parent: create a new node for every literal or read occurrence. References to functions and bindings can share a target. Failed batches leave the revision unchanged.",
            false,
        ),
        Tool::Build => typed_tool::<Build>(
            name,
            "Build the committed revision for development. Set revision and optionally snapshot_sha256 to use an inspected snapshot. Returns status:built. Use deliver to verify and publish a release. For C exports, choose dylib, object, or static_archive for a self-contained .a with its SHA-256. Generate C/C++ declarations with c_header for exports or c_import_header for imports. Use a new filename in the project directory.",
            false,
        ),
        Tool::Verify => typed_tool::<VerificationRequest>(
            name,
            "Run saved acceptance conditions. Send api_case:{target,case,revision?} alone to run specific cases against one public API without storing examples. Targeted checks require a complete implementation without file or external effects. Use strict:true to fail if saved checks fail or remain unresolved. Use summary:true for counts and a few counterexamples. Supply reference:filename.spg.json when an earlier passing snapshot is available. A unique passing edit is returned in suggested_call; alternatives are in snapshot_diagnostics. Apply the revision-bound suggestion if it matches the intended change. Omit summary for all checks. Set reuse:true to reuse completed native observations and approved proofs of unchanged functions in this session. For an approved baseline, export_baseline_evidence records pure observations and export_library_evidence also records C return values and output assertions from a verified library.",
            true,
        ),
        Tool::Deliver => typed_tool::<Deliver>(
            name,
            "Verify and publish a tested artifact to a new filename. Send edits to commit a change, or edits:[] to use the committed revision unchanged. Set dry_run:true for a release preflight receipt. With a host release policy, pass its preflight_sha256 as expected_preflight_sha256 and any preflight_allocation_nonce when publishing the same candidate. Executables require an exit-code example. Dylib and self-contained static_archive require a C export example. Set preserve_from to the full Git ID of an approved baseline. baseline_evidence reads approved observations from that commit. Set allow_toolchain_change:true to use a trusted historical record on the same native target and execute the candidate. Use plan_from with an approved requirements commit to require its retained checks. With both commits, revise_requirements selects specific old checks, or revise_requirements_for selects changed checks directly attached to one target in the approved plan. Set max_fold_buffer_bytes on executables to cap each file fold for this release. Set export_library_evidence:true for the published C library SHA-256 and its accepted observations. A release policy configured by the host supplies fixed approvals automatically. With a host-approved requirements plan or observation probe, selection publishes the sole passing candidate. Provide metric to choose the unique best passing candidate with a metrics probe. Top-level edits are shared across candidates. If publication fails after commit, retry with edits:[] and a new name.",
            false,
        ),
        Tool::Recover => {
            let revision = json!({"type":"integer","minimum":0,"maximum":u32::MAX});
            let reference_example = wire::reference("ReferenceExample");
            tool(
                name,
                "For a regression in an existing saved behavior, start with recover. It finds the nearest passing Git ancestor, checks the current native examples and retained proofs, and commits the unique verified repair. A successful receipt gives the committed revision and checked requirements. restored_c_binding names an updated C entry and both implementation IDs with its C ABI preserved. Use the receipt for those checks. When examples pass, it can repair a retained result proof with a unique expression or rebuild an affine function for a direct proof. Module recovery requires pure call paths and coverage of all affected public functions. Set repair_independent:true to restore disjoint module regressions in one commit. It checks all retained proofs before commit. The receipt gives restored_expression, restored_affine_body, or restored_expressions. If candidates disagree, retain_example pins the reference commit and reuses saved inputs. For separate repair_group values, send up to four examples together. For generated inputs, pass with_argument or with_arguments from the diagnostic, plus the exact revision, intended result and statement. When the request explicitly calls for keeping historical results, give its statement as preserve_reference so the Kernel can observe the ancestor on distinguishing inputs. Retained preserve_reference policies can resolve covered functions in later sessions.",
                json!({"revision":revision,"preserve_reference":{"type":"string","minLength":1},"repair_independent":{"type":"boolean"},
                "retain_example":{"type":"object","additionalProperties":false,
                "required":["reference_commit"],"oneOf":[{"required":["example"]},{"required":["examples"]}],
                "properties":{"reference_commit":{"type":"string"},"example":reference_example,
                    "examples":{"type":"array","minItems":2,"maxItems":native::history_repair::MAX_APPROVED_EXAMPLES,"items":reference_example}}}}),
                &[],
                false,
            )
        }
        Tool::Review => review_tool(name),
        Tool::InspectCHeader => typed_tool::<InspectCHeader>(
            name,
            "Read selected C prototypes in a project header. For new wrappers that pass a seed through byte views, request just the new symbols. Use byte_pipeline.candidate_call when the accumulator and view order match your requirement. It includes the current revision; no separate node or schema lookup is needed. To add retained examples and publish in one delivery, also pass release {output,preserve_from} with the approved Git commit (or HEAD). If multiple old C entries have retained examples, select release.example_entry. If more typed accumulators exist, select the correct accumulator. Use import_c_header for mapped imports and its wrapper field to generate typed forwarding functions. Use export_c_header to bind other prototypes to existing functions.",
            true,
        ),
        Tool::AliasCExport => typed_tool::<Alias>(
            name,
            "Call directly with module, symbol and case to select, add and verify a C export alias in one transaction. Checks all module candidates unless names limits them. Commits only when one compatible candidate matches and all others differ. Runs the selected examples through the new C symbol and checks saved requirements. An applied receipt confirms the exact C alias and preserved existing nodes and entry. By default uses the current locked revision; pass revision to pin an earlier preview. Refer to a saved case by requirement ID to include saved output bytes. Set inherit_examples:true to copy retained examples to the alias.",
            false,
        ),
    };
    let is_apply = kind == Tool::Apply;
    let is_delivery = kind == Tool::Deliver;
    let has_edit_batch = is_apply || is_delivery;
    if has_edit_batch {
        // The request type supplies the batch bounds. Project the edit items for this catalog.
        let edits = &mut tool["inputSchema"]["properties"]["edits"]["items"];
        if catalog == Catalog::Compact {
            *edits =
                json!({"type":"object","required":["op"],"properties":{"op":wire::edit_names()}});
            tool["description"] = json!(if is_delivery {
                "Commit and publish the tested executable or library using apply edits. Set dry_run:true to preflight a candidate. Requires a saved example for the emitted artifact. Use describe with edit for one edit or with tool:deliver and detail:full for all definitions."
            } else {
                "Validate ordered edits against a revision and commit atomically. Use verify:true to run saved examples. Use describe with edit to get the selected operation's fields and usage guidance."
            });
        } else {
            *edits = json!({"oneOf":wire::edits()["oneOf"]});
        }
    }
    if is_delivery {
        request_shape::delivery_constraints(&mut tool["inputSchema"]);
        let schema = &mut tool["inputSchema"];
        let mut confirmation = wire::generate::<ConfirmPreflight>();
        let confirmation_properties = confirmation["properties"]
            .as_object_mut()
            .expect("confirmation properties");
        let confirmation_size = confirmation_properties.len();
        schema["properties"]
            .as_object_mut()
            .expect("delivery properties")
            .append(confirmation_properties);
        let delivery_required = schema
            .as_object_mut()
            .expect("delivery schema")
            .remove("required")
            .expect("required delivery properties");
        schema["oneOf"] = json!([
            {"required":delivery_required,"not":{"required":confirmation["required"]}},
            {"required":confirmation["required"],"maxProperties":confirmation_size}
        ]);
    }
    if is_apply {
        request_shape::apply_constraints(&mut tool["inputSchema"]);
    }
    if catalog == Catalog::Full && (is_apply || is_delivery) {
        tool["inputSchema"]["allOf"]
            .as_array_mut()
            .expect("edit constraints")
            .push(request_shape::completion_batch());
    }
    if kind == Tool::Build {
        let schema = &mut tool["inputSchema"];
        request_shape::restrict_artifact_output(schema);
        schema["allOf"].as_array_mut().expect("tool constraints").push(json!({
            "if":{"required":["snapshot_sha256"],"properties":{"snapshot_sha256":{"type":"string"}}},
            "then":{"required":["revision"],"properties":{"revision":{"type":"integer"}}}
        }));
    }
    if has_edit_batch || tool["inputSchema"].get("$defs").is_none() {
        wire::attach_definitions(&mut tool["inputSchema"]);
    }
    tool
}

fn review_tool(name: &str) -> Value {
    let id = json!({"type":"integer","minimum":1,"maximum":u32::MAX});
    let git_commit = commit_schema();
    let mut review = typed_tool::<Review>(
        name,
        "Compare with a sibling base snapshot or a tracked base_commit (HEAD or full Git commit ID). List affected requirements, public boundaries, or functions. Use impact_path with target for a short dependency path to a change site. With an exact base_commit, use equivalence with target to check matching pure functions with scalar or record values for all inputs. For byte reports, set domain:{accept,direction} to check approved results across a change in accepted input. Use postcondition with base_predicate to check a Boolean function from that commit. Use preservation for one summary of inherited rules, examples and public C declarations. Use requirement_changes for changed contracts, prior_rules to recheck old delegation, file effects and file read bounds, prior_c_abi for missing public C symbols or changed C signatures, or file_effect_changes for changed file argument roles and unresolved effects. Use prior_summary to replay superseded native examples; prior_examples pages the details. With either native section, use example_scope:affected to include unchanged retained examples in scope and compare_baseline:true to run the same examples on both versions. With base_commit, reuse:true reuses completed historical example observations in this session.",
        true,
    );
    review["inputSchema"]["oneOf"] = json!([{"required":["base"]},{"required":["base_commit"]}]);
    review["inputSchema"]["allOf"] = json!([{
        "if":{"required":["section"],"properties":{"section":{"const":"equivalence"}}},
        "then":{"required":["base_commit","target"],"properties":{"base_commit":git_commit,"target":id},
                "not":{"required":["after"]}}
    },{
        "if":{"required":["section"],"properties":{"section":{"const":"postcondition"}}},
        "then":{"required":["base_commit","target","base_predicate"],"properties":{"base_commit":git_commit,"target":id,"base_predicate":id},
                "not":{"required":["after"]}},
        "else":{"not":{"required":["base_predicate"]}}
    },{
        "if":request_shape::enabled("reuse"),
        "then":{"required":["base_commit"]}
    },{
        "if":request_shape::enabled("allow_toolchain_change"),
        "then":{"required":["baseline_evidence"],"properties":{"baseline_evidence":{"type":"string"}}}
    },{
        "if":{"required":["baseline_evidence"],"properties":{"baseline_evidence":{"type":"string"}}},
        "then":{"required":["base_commit"],"properties":{"base_commit":git_commit}}
    }]);
    review
}

fn commit_schema() -> Value {
    json!({"type":"string","pattern":crate::history::COMMIT_ID_PATTERN})
}

fn tool(
    name: &str,
    description: &str,
    properties: Value,
    required: &[&str],
    read_only: bool,
) -> Value {
    let schema = json!({"type":"object","properties":properties,"required":required,"additionalProperties":false});
    schema_tool(name, description, schema, read_only)
}

fn typed_tool<T: schemars::JsonSchema>(name: &str, description: &str, read_only: bool) -> Value {
    let mut schema = wire::generate::<T>();
    schema
        .as_object_mut()
        .expect("tool input schema")
        .entry("type")
        .or_insert(json!("object"));
    schema_tool(name, description, schema, read_only)
}

fn schema_tool(name: &str, description: &str, schema: Value, read_only: bool) -> Value {
    json!({
        "name":name,"description":description,
        "inputSchema":schema,
        "annotations":{"readOnlyHint":read_only,"openWorldHint":false}
    })
}
