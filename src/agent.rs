mod api_usage;
mod case_alias;
mod release_selection;

use crate::{
    call_policy::{CallPolicy, MAX_EXCEPTIONS},
    check::MAX_DEPTH,
    diagnostic::{DraftReceipt, summarize_native_failures},
    effects::EffectIndex,
    kernel::{EditChecks, Kernel, Outcome, ReleaseChecks, VerifiedRelease, failure},
    model::{BYTE_LIMIT, FileEffect, Graph, Id, Input, Literal, NativeTarget, Node, Type},
    native,
    protocol::{Request, execute},
    refactor::{IdOrName, PublicMigration, resolve_module},
    review::{
        Baseline, ExampleScope, Projection, Section as ReviewSection,
        plan::MAX_REQUIREMENT_REVISIONS,
        proofs,
        verification::{Verify, add_proof_reuse_counts, verify},
    },
};
use release_selection::{MAX_RELEASE_CANDIDATES, ReleaseSelection, select_release};
use serde::{Deserialize, Serialize, Serializer, ser::SerializeMap};
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsStr,
    ops::Bound::{Excluded, Unbounded},
    path::{Path, PathBuf},
};

const PAGE: usize = 20;
const MAX_NAMES: usize = 32;
const MAX_NODES: usize = 32;
const MAX_SUBTREES: usize = 8;
const SUBTREE_PAGE: usize = 64;
const MAX_SUBTREE_PAGE: usize = 128;
const OVERVIEW_PARAMETER_BYTES: usize = 2 * 1024;
const OVERVIEW_NODE_BYTES: usize = 12 * 1024;
const MAX_EDITS: usize = 256;
const NODE_GUIDE: &str = include_str!("../docs/NODES.md");

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Catalog {
    Standard,
    Full,
    Compact,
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

pub(crate) fn tools(catalog: Catalog) -> Value {
    let release_selection_schema = json!({"type":"object","additionalProperties":false,"required":["candidates"],"dependentRequired":{"direction":["metric"]},
                    "properties":{"metric":{"type":"string","pattern":"^[A-Za-z0-9_]{1,48}$"},"direction":{"enum":["min","max"]},
                        "candidates":{"type":"array","minItems":2,"maxItems":MAX_RELEASE_CANDIDATES,
                            "items":{"type":"object","additionalProperties":false,"required":["name","edits"],
                                "properties":{"name":{"type":"string","pattern":"^[A-Za-z0-9_]{1,48}$"},
                                    "edits":{"type":"array","maxItems":MAX_EDITS,"items":{"type":"object","required":["op"],
                                        "properties":{"op":{"enum":["insert","replace","remove","set_entry","set_requirement_retained"]}}}}}}}}});
    let id = json!({"type":"integer","minimum":1,"maximum":u32::MAX});
    let mut page_cursor = id.clone();
    page_cursor["description"] = json!(
        "Omit for the first page. Use a positive next_after to continue. A null next_after ends pagination."
    );
    let revision = json!({"type":"integer","minimum":0,"maximum":u32::MAX});
    let node = node_schema(&id);
    let depth = json!({"type":"integer","minimum":0,"maximum":MAX_DEPTH});
    let literal = literal_schema();
    let scalar_case = json!({"type":"object","required":["inputs","expected_result"],"additionalProperties":false,
                            "properties":{"inputs":{"type":"array","items":literal},"expected_result":literal}});
    let saved_case = json!({"type":"object","required":["from_requirement"],"additionalProperties":false,
                           "properties":{"from_requirement":id,"expected_result":node["properties"]["expected_result"]}});
    let api_case = json!({
                  "description":"Compare direct saved examples at exact typed inputs, including output buffer initial bytes. A saved case can require return fields and output bytes. With from_requirement, optionally give expected_result of the same type to reuse the input and request another return value. Use all_of for several distinct inputs with the same signature. Each entry matches if every case has a complete agreeing example, differs if any case has a known difference, and is unrecorded when evidence is missing. Conflicting evidence takes precedence. incompatible means the input or result types do not fit. Substitution and path examples are excluded.",
                  "oneOf":[scalar_case,saved_case,{"type":"object","required":["all_of"],"additionalProperties":false,
                        "properties":{"all_of":{"type":"array","minItems":api_usage::MIN_CASES,
                            "maxItems":api_usage::MAX_CASES,"items":{"oneOf":[scalar_case,saved_case]}}}}]});
    let for_call = json!({
        "type":"object","additionalProperties":false,
         "required":["allowed_file_effects"],
        "properties":{
            "parameters":{"type":"array","maxItems":api_usage::MAX_CALL_PARAMETERS,"items":node["properties"]["returns"]},
            "returns":node["properties"]["returns"],
            "require_retained":{"type":"boolean"},
            "allowed_file_effects":{"type":"array","maxItems":api_usage::MAX_CALL_PERMISSIONS,"uniqueItems":true,"items":{"oneOf":[
                {"enum":["read","write"]},
                {"type":"object","additionalProperties":false,"required":["effect","argument"],
                    "properties":{"effect":{"enum":["read","write"]},"argument":{"type":"integer","minimum":0,"maximum":api_usage::MAX_CALL_PARAMETERS - 1}}}
            ]}}
        }
    });
    let matching = json!({"oneOf":[
        {"type":"object","properties":{"name":{"type":"string"}},"required":["name"],"additionalProperties":false},
        {"type":"object","properties":{"literal":literal},"required":["literal"],"additionalProperties":false}
    ]});
    let output = json!({"type":"string","pattern":"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$"});
    let diagnostics = json!({"enum":["full","summary"],"description":"Use summary for counts and up to four samples of failed native examples. Other diagnostics are kept."});
    let receipt = json!({"enum":["full","summary"],"description":"Use summary to count verified requirements and changes in a successful receipt."});
    let git_commit = commit_schema();
    let selection = json!({"oneOf":[id,{"type":"object","required":["value"],"properties":{"value":literal},"additionalProperties":false}]});
    let policy = json!({"type":"object","required":["function","argument","value"],"additionalProperties":false,
        "properties":{"function":id,"argument":{"type":"integer","minimum":0},"value":literal,
        "exceptions":{"type":"array","maxItems":MAX_EXCEPTIONS,"items":{"type":"object","required":["caller","value"],
        "additionalProperties":false,"properties":{"caller":id,"value":literal}}}}});
    let id_or_name = json!({"oneOf":[id,{"type":"string"}]});
    let public_function = json!({"oneOf":[id,{"type":"object","required":["module","name"],
        "properties":{"module":id_or_name,"name":{"type":"string"}},"additionalProperties":false}]});
    let migration = json!({"type":"object","additionalProperties":false,"required":["function","literal","name","variant","caller_modules"],
        "properties":{"function":public_function,"literal":selection,"name":{"type":"string"},"variant":{"type":"string"},"retain_delegation":{"type":"string","minLength":1},
            "caller_modules":{"type":"array","items":id_or_name,"uniqueItems":true}}});
    let derived_inputs = json!({"type":"array","items":{"anyOf":[node["properties"]["inputs"]["items"],
        {"type":"object","properties":{"from_input":{"type":"integer","minimum":0}},
            "required":["from_input"],"additionalProperties":false}]}});
    let argument_override = json!({"type":"object","additionalProperties":false,"required":["position","value"],
        "properties":{"position":{"type":"integer","minimum":0},"value":literal}});
    let reference_example = json!({"type":"object","additionalProperties":false,"required":["from_requirement"],
        "properties":{"from_requirement":id,"expected_result":node["properties"]["expected_result"],"statement":{"type":"string","minLength":1},
            "with_argument":argument_override,"with_arguments":{"type":"array","minItems":2,"maxItems":2,"items":argument_override}},
        "not":{"required":["with_argument","with_arguments"]},
        "dependentRequired":{"with_argument":["expected_result","statement"],"with_arguments":["expected_result","statement"]}});
    let result_bindings = json!({"type":"array","items":{"type":"object","properties":{"field":id,"binding":id},
        "required":["field","binding"],"additionalProperties":false}});
    let position = json!({"type":"integer","minimum":0});
    let import_bindings = json!({"type":"array","items":{"oneOf":[
        {"type":"object","required":["kind","parameter"],"additionalProperties":false,
            "properties":{"kind":{"const":"value"},"parameter":position}},
        {"type":"object","required":["kind","address","length"],"additionalProperties":false,
            "properties":{"kind":{"const":"bytes"},"address":position,"length":position}},
        {"type":"object","required":["kind","parameter","resource"],"additionalProperties":false,
            "properties":{"kind":{"const":"resource"},"parameter":position,"resource":id}}
    ]}});
    let c_imports = json!({"type":"array","minItems":1,"maxItems":native::c_interface::MAX_SYMBOLS,"items":{
        "type":"object","required":["symbol","arguments"],"additionalProperties":false,
        "properties":{"symbol":node["properties"]["symbol"],"id":id,"arguments":import_bindings,
            "archive":node["properties"]["archive"],"result":node["properties"]["result"]["oneOf"][1],
            "on_overflow":literal,"non_null_empty":node["properties"]["non_null_empty"],
            "wrapper":{"type":"object","additionalProperties":false,"required":["module","name","parameters"],
                "description":"Generate a public SPG function that forwards the logical arguments to this C import.",
                "properties":{"module":id_or_name,"name":{"type":"string","minLength":1},
                    "parameters":{"type":"array","items":{"type":"string","minLength":1}}}}}
    }});
    let edit_requirements = json!([
        {"if":{"properties":{"op":{"const":"extract_parameter"}}},"then":{"properties":{"function":id}}},
        {"if":{"properties":{"op":{"const":"propagate_parameter"}}},"then":{"required":["sources","target","target_parameter","name","previous"]}},
        {"if":{"properties":{"op":{"const":"change_call_argument"}}},"then":{"required":["callee","caller","parameter","from","to"]}},
        {"if":{"properties":{"op":{"const":"bind_c_argument"}}},"then":{"required":["symbol","variant","argument","value"]}},
        {"if":{"properties":{"op":{"const":"inherit_c_examples"}}},"then":{"required":["id"]}},
        {"if":{"properties":{"op":{"const":"import_c_header"}}},"then":{"required":["header","imports"]}},
        {"if":{"properties":{"op":{"const":"update_native_archive"}}},"then":{"required":["id","header"],
            "oneOf":[{"required":["sha256"]},{"required":["targets"]}]}},
        {"if":{"properties":{"op":{"const":"export_c_header"}}},"then":{"required":["header","exports"]}},
        {"if":{"properties":{"op":{"const":"declare_c_contracts"}}},"then":{
            "properties":{"module":{"type":"string"}},"required":["header","module","contracts"]}},
        {"if":{"properties":{"op":{"const":"export_function"}}},"then":{
            "properties":{"module":id,"function":id},"required":["module","function"]}},
        {"if":{"properties":{"op":{"const":"retain_c_observations"}}},"then":{"required":["observations"]}},
        {"if":{"properties":{"op":{"const":"export_c_byte_pipelines"}}},"then":{"required":["header","accumulator","pipelines"]}},
        {"if":{"properties":{"op":{"const":"plan_c_byte_pipeline"}}},"then":{"required":["symbol","views","statement","example_source"]}},
        {"if":{"properties":{"op":{"const":"repair_from_snapshot"}}},"then":{"required":["reference"]}},
        {"if":{"properties":{"op":{"const":"restore_result_fields"}}},"then":{"required":["requirement","reference_commit"]}},
        {"if":{"properties":{"op":{"const":"merge_literals"}}},"then":{"required":["base","incoming"]}},
        {"if":{"properties":{"op":{"const":"derive_example"}}},"then":{"properties":{"function":id},"required":["from_requirement","function","statement"]}},
        {"if":{"properties":{"op":{"const":"derive_compatibility_predicate"}}},"then":{"properties":{"function":id},"required":["function","except_when","name"]}},
        {"if":{"properties":{"op":{"const":"inherit_reference_examples"}}},"then":{"properties":{"function":id},
            "required":["source_entry","function","reference_commit","reference_snapshot","reference_function","legacy_field","reference_fields","statement"]}},
        {"if":{"properties":{"op":{"const":"expose_return_details"}}},"then":{"required":["function","variant","record","legacy_field","bindings"]}},
        {"if":{"properties":{"op":{"const":"pack_parameters"}}},"then":{"required":["function","variant","name","pack","caller_modules"]}},
        {"if":{"properties":{"op":{"enum":["enforce_file_policy","enforce_call_scope","enforce_parameter_flow","implement_delegation"]}}},"then":{"required":["requirement"]}},
        {"if":{"properties":{"op":{"const":"implement_file_reductions"}}},"then":{"properties":{"function":id},"required":["function","reducers","max_buffer_bytes"]}},
        {"if":{"properties":{"op":{"const":"complete_call"}}},"then":{"properties":{"function":id},"required":["function","library"]}},
        {"if":{"properties":{"op":{"const":"complete_affine"}}},"then":{"properties":{"function":id},"required":["function"]}},
        {"if":{"properties":{"op":{"const":"complete_dispatch"}}},"then":{"properties":{"function":id},"required":["function","library","flag"]}}
    ]);
    let mut edits = json!({"type":"array","minItems":0,"maxItems":MAX_EDITS,
                "items":{"type":"object","required":["op"],"properties":{
                    "op":{"enum":["insert","replace","remove","set_entry","set_requirement_retained","export_function","derive_example","derive_compatibility_predicate","inherit_reference_examples","enforce_file_policy","enforce_call_scope","enforce_parameter_flow","implement_delegation","implement_file_reductions","complete_call","complete_affine","complete_dispatch","extract_parameter","propagate_parameter","introduce_variant","pack_parameters","expose_return_details","bind_c_argument","inherit_c_examples","import_c_header","update_native_archive","export_c_header","declare_c_contracts","retain_c_observations","export_c_byte_pipelines","plan_c_byte_pipeline","change_call_argument","repair_literal","repair_from_snapshot","restore_result_fields","merge_literals"]},
                    "symbol":{"type":"string"},"argument":{"type":"integer","minimum":0},"value":{"type":"integer","minimum":i32::MIN,"maximum":i32::MAX},
                    "from_requirement":id,"requirement":id,"library":id,"statement":{"type":"string"},"inputs":derived_inputs,"expected_result":node["properties"]["expected_result"],"substitute":node["properties"]["substitute"],
                    "reference":{"type":"string"},"retain_example":reference_example,"base":{"type":"string"},"incoming":{"type":"string"},"caller":id_or_name,"callee":id_or_name,"parameter":id_or_name,"from":literal,"to":literal,
                    "function":public_function,"literal":selection,"name":{"type":"string"},"variant":{"type":"string"},"retain_delegation":{"type":"string","minLength":1},"caller_modules":{"type":"array","items":id_or_name,"uniqueItems":true},"id":id,"node":node,"retained":{"type":"boolean"},"entry":{"type":["integer","null"],"minimum":1,"maximum":u32::MAX},
                    "record":id,"legacy_field":id,"bindings":result_bindings
                },"allOf":edit_requirements,"additionalProperties":false}});
    edits["items"]["properties"]["sources"] =
        node["properties"]["parameter_flow"]["properties"]["sources"].clone();
    edits["items"]["properties"]["reducers"] = json!({"type":"array","items":{
        "type":"object","additionalProperties":false,"required":["field","initial","update"],
        "properties":{"field":id,"initial":literal,"update":id}}});
    edits["items"]["properties"]["max_buffer_bytes"] =
        json!({"type":"integer","minimum":1,"maximum":crate::model::BYTE_LIMIT});
    edits["items"]["properties"]["retain_parameter_flow"] = json!({"type":"string","minLength":1});
    edits["items"]["properties"]["target"] = id.clone();
    edits["items"]["properties"]["target_parameter"] = id.clone();
    edits["items"]["properties"]["previous"] = literal.clone();
    edits["items"]["properties"]["inherit_examples"] = json!({"type":"boolean"});
    edits["items"]["properties"]["except_when"] = id.clone();
    edits["items"]["properties"]["observe_retained_examples"] = json!({"type":"boolean"});
    edits["items"]["properties"]["source_entry"] = id.clone();
    edits["items"]["properties"]["from_export"] = id.clone();
    edits["items"]["properties"]["reference_commit"] = git_commit.clone();
    edits["items"]["properties"]["reference_snapshot"] = json!({"type":"string"});
    edits["items"]["properties"]["reference_function"] = id.clone();
    edits["items"]["properties"]["reference_fields"] = json!({"type":"array","items":{
        "type":"object","properties":{"field":id,"reference_field":id},
        "additionalProperties":false,"required":["field","reference_field"]}});
    edits["items"]["properties"]["pack"] =
        node["properties"]["delegation"]["properties"]["pack"].clone();
    edits["items"]["properties"]["pack"]["required"] = json!(["start", "record"]);
    edits["items"]["properties"]["flag"] = id.clone();
    edits["items"]["properties"]["byte_fold"] = json!({"type":"boolean"});
    edits["items"]["properties"]["native_oracle"] = json!({"type":"object","additionalProperties":false,
        "required":["file","header","sha256","export"],"properties":{"file":{"type":"string"},
            "header":{"type":"string"},"sha256":{"type":"string","pattern":"^[a-f0-9]{64}$"},"export":id}});
    edits["items"]["properties"]["header"] = json!({"type":"string"});
    edits["items"]["properties"]["sha256"] = node["properties"]["sha256"].clone();
    edits["items"]["properties"]["targets"] = archive_targets_schema();
    edits["items"]["properties"]["accumulator"] = id_or_name.clone();
    edits["items"]["properties"]["example_source"] = json!({"type":"object","required":["commit","entry"],
        "properties":{"commit":git_commit,"entry":id},"additionalProperties":false});
    edits["items"]["properties"]["isolate_as"] = json!({"type":"string","minLength":1});
    edits["items"]["properties"]["views"] =
        node["properties"]["delegation"]["properties"]["views"].clone();
    edits["items"]["properties"]["pipelines"] = json!({"type":"array","minItems":1,
      "maxItems":native::c_interface::MAX_SYMBOLS,"items":{
        "type":"object","required":["symbol"],"additionalProperties":false,
        "properties":{"symbol":node["properties"]["symbol"],
            "views":node["properties"]["delegation"]["properties"]["views"]}
    }});
    edits["items"]["properties"]["observations"] = json!({"type":"string"});
    edits["items"]["properties"]["imports"] = c_imports;
    edits["items"]["properties"]["exports"] = json!({"type":"array","minItems":1,
    "maxItems":native::c_interface::MAX_SYMBOLS,"items":{
        "type":"object","required":["symbol","function"],"additionalProperties":false,
        "properties":{"symbol":node["properties"]["symbol"],"function":id,"id":id}
    }});
    edits["items"]["properties"]["module"] = id_or_name.clone();
    edits["items"]["properties"]["contracts"] = json!({"type":"array","minItems":1,
        "maxItems":native::c_interface::MAX_SYMBOLS,"items":{
        "type":"object","required":["symbol","arguments"],"additionalProperties":false,
        "properties":{
            "symbol":node["properties"]["symbol"],
            "arguments":{"type":"array","items":{"oneOf":[import_bindings["items"]["oneOf"][0],import_bindings["items"]["oneOf"][1]]}},
            "on_negative_length":literal,
            "returned_lengths":{"type":"array","items":{"type":"object","required":["parameter","name"],
                "properties":{"parameter":position,"name":{"type":"string"}},"additionalProperties":false}}
        }
    }});
    let mut review = tool(
        "review",
        "Compare with a sibling base snapshot or a tracked base_commit (HEAD or full Git commit ID). List affected requirements, public boundaries, or functions. Use impact_path with target for a short dependency path to a change site. With an exact base_commit, use equivalence with target to check matching pure functions with scalar or record values for all inputs. Use postcondition with base_predicate to check a Boolean function from that commit. Use preservation for one summary of inherited rules, examples and public C declarations. Use requirement_changes for changed contracts, prior_rules to recheck old delegation, file effects and file read bounds, prior_c_abi for missing public C symbols or changed C signatures, or file_effect_changes for changed file argument roles and unresolved effects. Use prior_summary to replay superseded native examples; prior_examples pages the details. With either native section, use example_scope:affected to include unchanged retained examples in scope and compare_baseline:true to run the same examples on both versions. With base_commit, reuse:true reuses completed historical example observations in this session.",
        json!({"base":{"type":"string"},"base_commit":{"type":"string"},"revision":revision,
            "section":{"enum":["requirements","requirement_changes","prior_rules","prior_c_abi","impact_path","preservation","prior_examples","prior_summary","boundaries","file_effect_changes","functions","equivalence","postcondition"]},"after":page_cursor,"target":id,"base_predicate":id,"compare_baseline":{"type":"boolean"},"reuse":{"type":"boolean"},"example_scope":{"enum":["superseded","affected"]},"baseline_evidence":{"type":"string"},"allow_toolchain_change":{"type":"boolean"}}),
        &[],
        true,
    );
    review["inputSchema"]["oneOf"] = json!([{"required":["base"]},{"required":["base_commit"]}]);
    review["inputSchema"]["allOf"] = json!([{
        "if":{"required":["section"],"properties":{"section":{"const":"equivalence"}}},
        "then":{"required":["base_commit","target"],"properties":{"base_commit":git_commit},
                "not":{"required":["after"]}}
    },{
        "if":{"required":["section"],"properties":{"section":{"const":"postcondition"}}},
        "then":{"required":["base_commit","target","base_predicate"],"properties":{"base_commit":git_commit},
                "not":{"required":["after"]}},
        "else":{"not":{"required":["base_predicate"]}}
    }]);
    let mut tools = json!([
        tool(
            "overview",
            "Get revision, entry, and root summaries. Use names for exact function matches with parameter names and types, or a module name or ID to list its functions. With view:public_api (SPG functions) or view:public_c_api (C symbols) and a selector, get signatures and relevant saved requirements; public_api includes declared file policies when present. Use case:{inputs,expected_result} to check supplied scalar values or case:{from_requirement} to reuse a saved example by ID. With case_decision:true, get a unique match or the reason selection is blocked across the entire selected scope. For file constraints use view:public_api and for_call:{allowed_file_effects} to check the entire selector directly. Add parameters or returns only when the requested signature matters. Add require_retained:true inside for_call when a retained guarantee is required. It selects by both the declared permission and its current verification, returns file_contract and module_name, or reports a pending contract. Permissions allow read/write on any path or on a zero-based path argument; [] allows neither. Use nodes to inspect details. Use include_file_effects:true for reachable file reads/writes, or include_file_paths:true for path argument origins. file_effect:read or write filters functions. For body details use nodes for specific IDs or a targeted subtree. Use include_nodes:true only when you need complete bodies for the selected roots (up to 12 KiB of node data per page). Set include_node_guide:true if you need node shapes. Use a positive next_after to continue; null ends pagination. next_id is allocated by the first insert of an apply on this revision.",
            json!({"after":page_cursor,"module":id_or_name,"view":{"enum":["public_api","public_c_api"]},"case":api_case,"case_decision":{"type":"boolean"},"for_call":for_call,"include_nodes":{"type":"boolean"},"include_node_guide":{"type":"boolean"},"include_file_effects":{"type":"boolean"},"include_file_paths":{"type":"boolean"},"file_effect":{"enum":["read","write"]},"names":{"type":"array","items":{"type":"string"},"maxItems":MAX_NAMES}}),
            &[],
            true
        ),
        tool(
            "nodes",
            "Read nodes by ID or within a subtree. Use subtree with matching:{name:...} for a named declaration or matching:{literal:...} for an exact scalar literal. Matches include the parent within the subtree. Use max_depth:2 to inspect the function outline, or incoming_to with incoming_context:true to trace a binding. Use incoming_kind:requirement to read requirements without paging through callers. For requirement metadata without file or byte fixture contents use file_sizes_only:true. Use subtrees for several roots. A subtree page has at most 128 nodes; continue with next_after.",
            json!({"ids":{"type":"array","items":id,"maxItems":MAX_NODES},"subtree":id,
                "max_depth":depth,"matching":matching,
                "subtrees":{"type":"array","minItems":1,"maxItems":MAX_SUBTREES,
                    "items":{"type":"object","properties":{"root":id,"after":page_cursor,"max_depth":depth,"matching":matching},"required":["root"],"additionalProperties":false}},
                "subtree_limit":{"type":"integer","minimum":1,"maximum":MAX_SUBTREE_PAGE},
                "file_sizes_only":{"type":"boolean"},"draft":{"type":"boolean"},"incoming_to":id,"incoming_kind":{"enum":IncomingKind::ALL},"incoming_context":{"type":"boolean"},"after":page_cursor}),
            &[],
            true
        ),
        tool(
            "describe",
            "Read the node guide, or set tool to retrieve one complete input schema.",
            json!({"tool":{"type":"string"}}),
            &[],
            true
        ),
        tool(
            "apply",
            "Validate and commit ordered edits atomically against a revision. For library changes, call_policy checks a literal at zero-based argument of every prior call to function, with optional exceptions by caller ID. Returns checked_calls, rejects changed call sites and unknown values. To change a caller-specific literal, change_call_argument {caller,callee,parameter,from,to} checks all direct calls in the caller and replaces their matching arguments together. Select functions by unique name or ID and parameters within the callee. Use derive_example with from_requirement to copy saved inputs and the expected result. Specify inputs such as [{from_input:0},3] or expected_result to change them. Use export_function {module,function} to add a public SPG function to a module without replacing its member list. Use enforce_file_policy {requirement} to route file operations or their call arguments to the unique role in a saved policy. implement_delegation {requirement} fills matching empty public wrappers from a saved forwarding contract, optionally projecting a detailed return record. For a field projection, set inherit_examples:true to copy retained examples that already specify that field to the wrappers. Use expose_return_details to publish existing parameter and local values in a record while preserving the old scalar API. Place complete_call {function,library} last, alone or after retained examples for that function. It selects the unique pure matching export using examples or approved proofs. For a supported byte traversal with a retained result proof, it can replace the per-byte update. Add byte_fold:true to construct the traversal in an empty function with that proof. When passing exports disagree, the diagnostic can show a native-confirmed input and each candidate's result. equivalent_results means their returns were proven identical. Prepend the approved result as a retained example to save it and complete the call atomically. To let Kernel query an approved prior scalar C implementation, set native_oracle {file,header,sha256,export}. It retains distinguishing observations only when one candidate is verified and committed. For a known affine i32 rule, complete_affine {function} derives the unique wrapping expression from retained examples. An underdetermined result gives an independent input and how many observations are still needed. Supply the approved result for that input as a retained example before the completion edit. With reference_commit, it derives the inputs from the approved pure implementation and requires all-input result equivalence. As a sole edit, complete_dispatch {function,library,flag} uses a Boolean parameter and retained examples to select both branch implementations. Use implement_file_reductions {function,reducers,max_buffer_bytes} to fill a path-to-record Hole with independent per-field updates over one file read. Each reducer specifies field, initial and update. Set verify:true to check saved examples. With repair_from_base:true, try to restore an unchanged retained function example from the committed graph before publishing ordinary edits. With reuse:true, unchanged native observations and approved proofs can be reused from this session. For two branches with only i32, bool or size literal changes, sole edit {op:merge_literals,base:common.spg.json,incoming:branch.spg.json} checks both sides and saved native conditions before commit. Given an earlier passing project snapshot, sole edit {op:repair_from_snapshot,reference:filename.spg.json} trials changed expressions reachable from the failed examples and restores a unique passing one. On ambiguity, inspect candidate IDs and any distinguishing_example before choosing the intended result. As a sole edit, restore_result_fields {requirement,reference_commit} restores a unique prior record field association per failing function and checks retained proofs and native examples. As the sole edit, {op:repair_literal} fits one integer literal in the sole failing function, requires one location and one value, and verifies every saved native condition before committing. Use bind_c_argument {symbol,variant,argument,value} to publish a C wrapper that fixes one zero-based i32/u32 parameter and keeps the original export. Encode u32 values by their signed i32 bit pattern. Set inherit_examples:true to copy matching retained cases into the new C boundary. inherit_c_examples {id} copies retained examples from a C export's implementation. from_export selects another committed export of the same function and matching C slots. For a retained C pipeline, plan_c_byte_pipeline {symbol,views,statement,example_source:{commit,entry}} prepares revised examples and a Hole. Set isolate_as to a new module function name to keep a shared implementation for other callers. Use it alone in apply and approve the plan before implementing it. Use op: insert {node}, replace {id,node}, remove {id}, set_entry {entry}, set_requirement_retained {id,retained}, extract_parameter {function,literal,name} to lift one i32, bool or size constant and update all graph callers. Use propagate_parameter to thread typed source parameters through private functions to a target argument with a known prior literal. Set retain_parameter_flow to a requirement statement to check future changes. Use enforce_parameter_flow {requirement} to repair known defaults under an unchanged retained policy. For public APIs introduce_variant {function,literal,name,variant,caller_modules} keeps the old signature, exports the new function, and migrates calls in the listed modules. Set retain_delegation to the requirement statement to enforce forwarding in future revisions. A single introduce_variant edit returns verified_migration: the Kernel checks the final graph against the base, including delegation, all prior call arguments and defaults, and unchanged nodes. For a batch request the same check with public_migration containing the five migration fields. For introduce_variant select function by ID or {module,name}, and modules by ID or exact name. Both operations accept literal:{value:3} (also accepts bool or {size:N}) to select a unique occurrence in the function, or a literal node ID. Insert allocates the next ID and allows forward references. Extraction consumes one parameter ID plus one ID per affected call. Each contained node has one parent: create a new node for every literal or read occurrence. References to functions and bindings can share a target. Failed batches leave the revision unchanged.",
            json!({"revision":revision,"verify":{"type":"boolean"},"reuse":{"type":"boolean"},"diagnostics":diagnostics,"receipt":receipt,
                "repair_from_base":{"type":"boolean"},"edits":edits,
                "draft":{"enum":["keep","resume","discard"],"description":"On failure keep private edits in this MCP session. Resume with corrections and saved checks, or discard with empty edits."},
                "call_policy":policy,"public_migration":migration}),
            &["revision", "edits"],
            false
        ),
        tool(
            "build",
            "Build the committed revision as an executable. For declared C exports, choose dylib or object. Generate C/C++ declarations with c_header for exports or c_import_header for imports. Use a new filename in the project directory.",
            json!({"output":output,"artifact":{"enum":["executable","dylib","object","c_header","c_import_header"]}}),
            &["output"],
            false
        ),
        tool(
            "verify",
            "Run saved acceptance conditions. Send api_case:{target,case,revision?} alone to run specific cases against one public API without storing examples. Targeted checks require a complete implementation without file or external effects. Use strict:true to fail if saved checks fail or remain unresolved. Use summary:true for counts and a few counterexamples. Supply reference:filename.spg.json when an earlier passing snapshot is available. A unique passing edit is returned in suggested_call; alternatives are in snapshot_diagnostics. Apply the revision-bound suggestion if it matches the intended change. Omit summary for all checks. Set reuse:true to reuse completed native observations and approved proofs of unchanged functions in this session. For an approved baseline, export_baseline_evidence records pure observations and export_library_evidence also records C return values and output assertions from a verified library.",
            json!({"reference":{"type":"string"},"summary":{"type":"boolean"},"strict":{"type":"boolean"},"reuse":{"type":"boolean"},"export_baseline_evidence":{"type":"boolean"},"export_library_evidence":{"type":"boolean"},
                "api_case":{"type":"object","additionalProperties":false,"required":["target","case"],
                    "properties":{"target":id,"case":api_case,"revision":revision}}}),
            &[],
            true
        ),
        tool(
            "deliver",
            "Verify and publish a tested artifact to a new filename. Send edits to commit a change, or edits:[] to use the committed revision unchanged. Set dry_run:true for a release preflight receipt. With a host release policy, pass its preflight_sha256 as expected_preflight_sha256 when publishing the same candidate. Executables require an exit-code example; dylib requires a C export example. Set preserve_from to the full Git ID of an approved baseline. baseline_evidence reads approved observations from that commit. Set allow_toolchain_change:true to use a trusted historical record on the same native target and execute the candidate. Use plan_from with an approved requirements commit to require its retained checks. With both commits, revise_requirements selects specific old checks, or revise_requirements_for selects changed checks directly attached to one target in the approved plan. Set max_fold_buffer_bytes on executables to cap each file fold for this release. Set export_library_evidence:true for the published C library SHA-256 and its accepted observations. A release policy configured by the host supplies fixed approvals automatically. With a host-approved observation probe, selection publishes the sole passing candidate. Provide metric to choose the unique best passing candidate with a metrics probe. Top-level edits are shared across candidates. If publication fails after commit, retry with edits:[] and a new name.",
            json!({"revision":revision,"edits":edits,"output":output,"call_policy":policy,"public_migration":migration,"diagnostics":diagnostics,"receipt":receipt,
                "artifact":{"enum":["executable","dylib"]},"export_library_evidence":{"type":"boolean"},"dry_run":{"type":"boolean"},
                "max_fold_buffer_bytes":{"type":"integer","minimum":1,"maximum":BYTE_LIMIT},
                "fold_lookup_budget_bytes":{"type":"integer","minimum":0,"maximum":u32::MAX},
                "fold_parallel_lanes":{"type":"integer","minimum":1,"maximum":native::fold_parallel::MAX_LANES},
                "expected_preflight_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
                "selection":release_selection_schema,
                "preserve_from":git_commit,"baseline_evidence":{"type":"string"},"allow_toolchain_change":{"type":"boolean"},"plan_from":git_commit,
                "revise_requirements":{"type":"array","items":id,"maxItems":MAX_REQUIREMENT_REVISIONS,"uniqueItems":true},
                "revise_requirements_for":id}),
            &["revision", "edits", "output"],
            false
        ),
        tool(
            "recover",
            "For a regression in an existing saved behavior, start with recover. It finds the nearest passing Git ancestor, checks the current native examples and retained proofs, and commits the unique verified repair. A successful receipt gives the committed revision and checked requirements. restored_c_binding names an updated C entry and both implementation IDs with its C ABI preserved. Use the receipt for those checks. When examples pass, it can repair a retained result proof with a unique expression or rebuild an affine function for a direct proof. Module recovery requires pure call paths and coverage of all affected public functions. Set repair_independent:true to restore disjoint module regressions in one commit. It checks all retained proofs before commit. The receipt gives restored_expression, restored_affine_body, or restored_expressions. If candidates disagree, retain_example pins the reference commit and reuses saved inputs. For separate repair_group values, send up to four examples together. For generated inputs, pass with_argument or with_arguments from the diagnostic, plus the exact revision, intended result and statement. When the request explicitly calls for keeping historical results, give its statement as preserve_reference so the Kernel can observe the ancestor on distinguishing inputs. Retained preserve_reference policies can resolve covered functions in later sessions.",
            json!({"revision":revision,"preserve_reference":{"type":"string","minLength":1},"repair_independent":{"type":"boolean"},
                "retain_example":{"type":"object","additionalProperties":false,
                "required":["reference_commit"],"oneOf":[{"required":["example"]},{"required":["examples"]}],
                "properties":{"reference_commit":{"type":"string"},"example":reference_example,
                    "examples":{"type":"array","minItems":2,"maxItems":native::history_repair::MAX_APPROVED_EXAMPLES,"items":reference_example}}}}),
            &[],
            false
        ),
        review,
        tool(
            "inspect_c_header",
            "Read selected C prototypes in a project header. For new wrappers that pass a seed through byte views, request just the new symbols. Use byte_pipeline.candidate_call when the accumulator and view order match your requirement. It includes the current revision; no separate node or schema lookup is needed. To add retained examples and publish in one delivery, also pass release {output,preserve_from} with the approved Git commit (or HEAD). If multiple old C entries have retained examples, select release.example_entry. If more typed accumulators exist, select the correct accumulator. Use import_c_header for mapped imports and its wrapper field to generate typed forwarding functions. Use export_c_header to bind other prototypes to existing functions.",
            json!({"header":{"type":"string"},"symbols":{"type":"array","minItems":1,
                "maxItems":native::c_interface::MAX_SYMBOLS,"items":{"type":"string"}},
                "release":{"type":"object","required":["output","preserve_from"],"additionalProperties":false,
                    "properties":{"output":output,"preserve_from":{"anyOf":[git_commit,{"const":"HEAD"}]},
                        "example_entry":id}}}),
            &["header", "symbols"],
            true
        ),
        tool(
            "alias_c_export",
            "Call directly with module, symbol and case to select, add and verify a C export alias in one transaction. Checks all module candidates unless names limits them. Commits only when one compatible candidate matches and all others differ. Runs the selected examples through the new C symbol and checks saved requirements. An applied receipt confirms the exact C alias and preserved existing nodes and entry. By default uses the current locked revision; pass revision to pin an earlier preview. Refer to a saved case by requirement ID to include saved output bytes. Set inherit_examples:true to copy retained examples to the alias.",
            json!({"revision":revision,
                   "module":id_or_name,"names":{"type":"array","items":{"type":"string"},"maxItems":MAX_NAMES},
                   "case":api_case,"symbol":node["properties"]["symbol"],"inherit_examples":{"type":"boolean"},
                   "diagnostics":{"enum":["summary","full"],"description":"Native failure details. Defaults to summary with counts and representative failed examples."}}),
            &["module", "case", "symbol"],
            false
        )
    ]);
    for tool in tools.as_array_mut().expect("the catalog is an array") {
        let name = tool["name"].as_str().expect("every tool has a name");
        if (name == "deliver" && catalog != Catalog::Full)
            || (name == "apply" && catalog == Catalog::Compact)
        {
            let description = if name == "deliver" {
                "Commit and publish the tested executable or dylib using apply edits. Set dry_run:true to preflight a candidate. Requires a saved example for the emitted artifact. Use describe with tool:deliver for the complete schema."
            } else {
                "Validate ordered edits against a revision and commit atomically. Use verify:true to run saved examples. Use describe with tool:apply for typed edit fields."
            };
            let item = &mut tool["inputSchema"]["properties"]["edits"]["items"];
            *item = json!({"type":"object","required":["op"],"properties":{"op":item["properties"]["op"]}});
            tool["description"] = json!(description);
        }
    }
    tools
}

fn size_schema() -> Value {
    json!({"type":["integer","string"],"minimum":0,"maximum":u64::MAX,"pattern":"^(0|[1-9][0-9]{0,19})$"})
}

fn commit_schema() -> Value {
    json!({"type":"string","pattern":"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$"})
}

fn archive_targets_schema() -> Value {
    json!({"type":"object","minProperties":1,"propertyNames":{"enum":NativeTarget::ALL},
        "additionalProperties":{"type":"string","pattern":"^[0-9a-f]{64}$"}})
}

fn literal_schema() -> Value {
    json!({"type":["integer","boolean","object"],"minimum":i32::MIN,"maximum":i32::MAX,
        "properties":{"size":size_schema()},"required":["size"],"additionalProperties":false})
}

fn node_schema(id: &Value) -> Value {
    let ids = json!({"type":"array","items":id});
    let ty = json!({"oneOf":[{"enum":["i32","bool","path","size","byte_view","byte_output"]},
        {"type":"object","properties":{"record":id},"required":["record"],"additionalProperties":false}]});
    let byte_items = json!({"type":"integer","minimum":0,"maximum":u8::MAX});
    let bytes = json!({"type":"array","items":byte_items,"maxItems":BYTE_LIMIT});
    let repeated = json!({"type":"object","properties":{"byte":byte_items,"count":{"type":"integer","minimum":0,"maximum":BYTE_LIMIT}},"required":["byte","count"],"additionalProperties":false});
    let files = json!({"type":"object","properties":{
        "setup":{"type":"object","additionalProperties":{"oneOf":[{"type":["string","array"],"items":byte_items,"maxItems":BYTE_LIMIT},repeated]}},
        "expect":{"type":"object","additionalProperties":{"oneOf":[{"type":["string","array","null"],"items":byte_items,"maxItems":BYTE_LIMIT},repeated]}}
    },"additionalProperties":false});
    let kinds = json!({"type":"string","enum":["native_archive","c_export","c_import","c_resource","module","record_type","record_field","record_value","record_get","function","parameter","block","let","set","if",
                "while","with_c_resource","i32","i32_table","bool","size","size_low_i32","view_len","view_byte","view_u32_le","view_equal","view_write_byte","read","array","load_element","store_element","array_len","binary","call","unsafe_c_call","hole","requirement",
                "byte_buffer","buffer_view","truncate_bytes","byte_len","byte_at","fold_file","append_byte","append_repeated_byte","append_i32","save_bytes"]});
    let record_literal = json!({"type":"object","properties":{
        "record":id,"fields":{"type":"object","propertyNames":{"pattern":"^[1-9][0-9]*$"},"additionalProperties":literal_schema()}},
        "required":["record","fields"],"additionalProperties":false});
    let native_inputs = json!({"type":"array","items":{"oneOf":[
        {"type":["integer","boolean","string"],"minimum":i32::MIN,"maximum":i32::MAX},
        bytes,
        record_literal,
        {"type":"object","properties":{"size":size_schema()},"required":["size"],"additionalProperties":false},
        {"type":"object","properties":{"output":{"type":"object","properties":{"initial":bytes,"expected":bytes},
            "required":["initial"],"additionalProperties":false}},"required":["output"],"additionalProperties":false}]}});
    let file_effects = json!({"oneOf":[
        {"type":"array","uniqueItems":true,"items":{"anyOf":[{"enum":["read","write"]},
        {"type":"object","properties":{"effect":{"enum":["read","write"]},"parameter":id},
            "required":["effect","parameter"],"additionalProperties":false},
        {"type":"object","properties":{"effect":{"enum":["read","write"]},"argument":{"type":"integer","minimum":0,"maximum":u32::MAX}},
            "required":["effect","argument"],"additionalProperties":false}]}},
        {"type":"object","required":["when","allow"],"additionalProperties":false,"properties":{
            "when":{"type":"object","required":["parameter","equals"],"additionalProperties":false,
                "properties":{"parameter":id,"equals":{"type":"boolean"}}},
            "allow":{"type":"array","uniqueItems":true,"items":{"enum":["read","write"]}}}}
    ]});
    let mut fields = json!({
            "kind":kinds, "symbol":{"type":"string","pattern":"^[A-Za-z_][A-Za-z0-9_]*$"},"arity":{"type":"integer","minimum":0,"maximum":u32::MAX},"import":id,
            "signature":{"type":"object","properties":{
                "params":{"type":"array","items":{"enum":["i32","u32","size","const_bytes","mutable_bytes","const_u8_bytes","mutable_u8_bytes","const_char_bytes","mutable_char_bytes"]}},
                "returns":{"enum":["i32","u32","size"]}},"required":["params","returns"],"additionalProperties":false},
            "name":{"type":"string"}, "ty":ty, "returns":ty,
            "record":id,"field":id,"fields":{"type":"array","items":{"oneOf":[id,
                {"type":"object","properties":{"field":id,"value":id},"required":["field","value"],"additionalProperties":false}]}},
            "repeat":{"type":"integer","minimum":0,"maximum":i32::MAX},"writable":{"type":"boolean"},"length":id,
            "range":{"type":"object","properties":{"left_offset":id,"right_offset":id,"length":id},
                "required":["left_offset","right_offset","length"],"additionalProperties":false},
            "op":{"type":"string","enum":["add","subtract","multiply","bit_xor","logical_shift_right","rotate_left","less_than","equal","and","or","size_add","size_subtract","size_shift_right","size_less_than"]},
            "value":{"type":["integer","boolean","string"],"minimum":i32::MIN,"maximum":u64::MAX,
                "pattern":"^(0|[1-9][0-9]{0,19})$"},
            "values":{"type":"array","items":{"type":"integer","minimum":i32::MIN,"maximum":i32::MAX}},
            "default":{"type":"integer","minimum":i32::MIN,"maximum":i32::MAX},
            "on_short":{"type":"integer","minimum":i32::MIN,"maximum":i32::MAX},
            "expected_result":{"oneOf":[literal_schema(),record_literal]},
            "statement":{"type":"string"},"retained":{"type":"boolean"},"preserve_reference":{"type":"boolean"},
            "allowed_file_effects":file_effects,
            "file_read_limits":{"type":"array","minItems":1,"items":{"type":"object","additionalProperties":false,
                "required":["max_bytes"],"properties":{"parameter":id,
                    "scope":{"enum":["per_read","per_invocation"],"default":"per_read"},
                    "max_bytes":{"type":"integer","minimum":0,"maximum":u32::MAX}}}},
            "inputs":native_inputs,
            "files":files,
            "substitute":{"type":"object","required":["function","replacement"],"additionalProperties":false,
                "properties":{"function":id,"replacement":id}},
            "exit_code":{"type":["integer","null"],"minimum":0,"maximum":255}
    });
    fields["non_null_empty"] =
        json!({"type":"array","items":{"type":"integer","minimum":0},"uniqueItems":true});
    fields["preserve_result_from"] = commit_schema();
    fields["postcondition"] = json!({"type":"object","required":["commit","predicate"],
        "properties":{"commit":commit_schema(),"predicate":id},"additionalProperties":false});
    fields["forbid_calls"] = json!({"type":"object","required":["modules"],"additionalProperties":false,
        "properties":{"modules":{"type":"array","items":id,"minItems":1,"uniqueItems":true},
            "except_callers":{"type":"array","items":id,"uniqueItems":true}}});
    fields["parameter_flow"] = json!({"type":"object","required":["sources","target_parameter","previous"],
        "additionalProperties":false,"properties":{
            "sources":{"type":"array","minItems":1,"items":{"type":"object","required":["function","parameter"],
                "additionalProperties":false,"properties":{"function":id,"parameter":id}}},
            "target_parameter":id,"previous":literal_schema()}});
    let digest = json!({"type":"string","pattern":"^[0-9a-f]{64}$"});
    fields["archive"] = json!({"oneOf":[digest,{"type":"object","required":["dependency"],
        "additionalProperties":false,"properties":{"dependency":id}}]});
    fields["sha256"] = digest.clone();
    fields["targets"] = json!({"oneOf":[ids, archive_targets_schema()]});
    for name in ["c_tag", "acquire", "release"] {
        fields[name] = fields["symbol"].clone();
    }
    fields["initial"] = id.clone();
    fields["state"] = id.clone();
    fields["byte"] = id.clone();
    fields["update"] = id.clone();
    fields["max_buffer_bytes"] =
        json!({"type":"integer","minimum":1,"maximum":crate::model::BYTE_LIMIT});
    fields["c_tag"]["description"] = json!(
        "Opaque C struct tag, or void for a handle represented by void *. The graph resource ID is still required when borrowing."
    );
    for name in [
        "resource",
        "scope",
        "acquire_scope",
        "on_unavailable",
        "release_result",
        "on_release_retained",
    ] {
        fields[name] = id.clone();
    }
    fields["release_returns"] = json!({"enum":["i32","u32","size"]});
    fields["release_retry"] = json!({"type":"object","required":["retained_result","fallback"],
        "additionalProperties":false,"properties":{"retained_result":literal_schema(),
            "fallback":fields["symbol"],"fallback_returns":fields["release_returns"]}});
    fields["require_release_result"] = json!({"type":"boolean"});
    fields["acquire_params"] = json!({"type":"array","items":{"enum":["i32","u32","size"]}});
    fields["borrow"] = json!({"type":"object","required":["resource"],"additionalProperties":false,
        "properties":{"resource":id,"argument":{"type":"integer","minimum":0}}});
    fields["acquire_borrow"] = fields["borrow"].clone();
    let position = json!({"type":"integer","minimum":0});
    fields["layout"] = json!({"type":"object","required":["arguments"],"additionalProperties":false,
    "properties":{"on_overflow":literal_schema(),"on_negative_length":literal_schema(),"arguments":{"type":"array","items":{"oneOf":[
        {"type":"object","required":["part","parameter"],"additionalProperties":false,
            "properties":{"part":{"enum":["address","value"]},"parameter":position}},
        {"type":"object","required":["part","parameter"],"additionalProperties":false,
            "properties":{"part":{"const":"length"},"parameter":position,"encoding":{"enum":["size","i32"]}}},
        {"type":"object","required":["part"],"additionalProperties":false,
            "properties":{"part":{"const":"resource"}}}
    ]}}}});
    fields["result"] = json!({"oneOf":[id,{"type":"object","required":["record","returned","lengths"],"additionalProperties":false,
        "properties":{"record":id,"returned":id,"lengths":{"type":"array","minItems":1,
            "items":{"type":"object","required":["parameter","field"],"additionalProperties":false,
                "properties":{"parameter":{"type":"integer","minimum":0},"field":id}}}}}]});
    let pack = json!({"type":"object","required":["start","record","fields"],"additionalProperties":false,
        "properties":{"start":position,"record":id,"fields":{"type":"array","items":id,"minItems":2,"uniqueItems":true}}});
    fields["delegation"] = json!({"type":"object","additionalProperties":false,
        "oneOf":[{"required":["function","default"],"maxProperties":2},{"required":["function","argument","value"],"maxProperties":3},
            {"required":["function","project"],"maxProperties":2},{"required":["function","field"],"maxProperties":2},
            {"required":["function","pack"],"maxProperties":2},{"required":["function","views"],"maxProperties":2},
            {"required":["flag","when_false","when_true"],"maxProperties":3}],
        "properties":{"function":id,"default":literal_schema(),"argument":{"type":"integer","minimum":0},
            "value":literal_schema(),"project":id,"field":id,"pack":pack,"flag":id,"when_false":id,"when_true":id,
            "views":{"type":"array","items":{"type":"integer","minimum":0,
                    "maximum":crate::check::byte_chain::MAX_VIEWS - 1},
                "maxItems":crate::check::byte_chain::MAX_VIEWS,"uniqueItems":true}}});
    for name in [
        "params",
        "statements",
        "args",
        "functions",
        "exports",
        "elements",
    ] {
        fields[name] = ids.clone();
    }
    for name in [
        "body",
        "binding",
        "condition",
        "array",
        "index",
        "buffer",
        "view",
        "source",
        "path",
        "count",
        "then_block",
        "else_block",
        "left",
        "right",
        "function",
    ] {
        fields[name] = id.clone();
    }
    json!({
        "type":"object",
        "description":"A flat SPG node. Use the fields for its kind as shown by describe.",
        "required":["kind"],
        "properties":fields,
        "allOf":[{"if":{"properties":{"kind":{"const":"native_archive"}}},
                   "then":{"required":["name"],"properties":{"targets":archive_targets_schema()},
                       "oneOf":[{"required":["sha256"]},{"required":["targets"]}]}},
                  {"if":{"properties":{"kind":{"const":"requirement"}}},"then":{"properties":{"targets":ids}}}],
        "additionalProperties":false
    })
}

fn tool(
    name: &str,
    description: &str,
    properties: Value,
    required: &[&str],
    read_only: bool,
) -> Value {
    json!({
        "name":name,"description":description,
        "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":false},
        "annotations":{"readOnlyHint":read_only,"openWorldHint":false}
    })
}

#[derive(Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum OverviewView {
    PublicApi,
    PublicCApi,
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum VerificationRequest {
    ApiCase { api_case: api_usage::NativeCase },
    Saved(Verify),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Overview {
    view: Option<OverviewView>,
    case: Option<api_usage::ExampleQuery>,
    for_call: Option<api_usage::CallContext>,
    #[serde(default)]
    case_decision: bool,
    #[serde(default)]
    include_node_guide: bool,
    #[serde(default)]
    include_nodes: bool,
    #[serde(default)]
    include_file_effects: bool,
    #[serde(default)]
    include_file_paths: bool,
    file_effect: Option<FileEffect>,
    #[serde(default, deserialize_with = "request_cursor")]
    after: Option<Id>,
    module: Option<IdOrName>,
    #[serde(default)]
    names: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Nodes {
    #[serde(default)]
    ids: Vec<Id>,
    subtree: Option<Id>,
    max_depth: Option<usize>,
    matching: Option<Match>,
    subtrees: Option<Vec<Subtree>>,
    subtree_limit: Option<usize>,
    incoming_to: Option<Id>,
    incoming_kind: Option<IncomingKind>,
    #[serde(default)]
    incoming_context: bool,
    #[serde(default)]
    file_sizes_only: bool,
    #[serde(default)]
    draft: bool,
    #[serde(default, deserialize_with = "request_cursor")]
    after: Option<Id>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Subtree {
    root: Id,
    #[serde(default, deserialize_with = "request_cursor")]
    after: Option<Id>,
    max_depth: Option<usize>,
    matching: Option<Match>,
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum Match {
    Name { name: String },
    Literal { literal: Literal },
}

impl Match {
    fn includes(&self, node: &Node) -> bool {
        match (self, node) {
            (
                Self::Name { name },
                Node::Module { name: actual, .. }
                | Node::RecordType { name: actual, .. }
                | Node::RecordField { name: actual, .. }
                | Node::Function { name: actual, .. }
                | Node::Parameter { name: actual, .. }
                | Node::Let { name: actual, .. }
                | Node::Array { name: actual, .. }
                | Node::ByteBuffer { name: actual, .. },
            ) => name == actual,
            (Self::Literal { literal }, node) => literal.matches(node) == Some(true),
            _ => false,
        }
    }
}

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Apply {
    revision: u32,
    call_policy: Option<CallPolicy>,
    public_migration: Option<PublicMigration>,
    #[serde(default)]
    verify: bool,
    #[serde(default)]
    reuse: bool,
    #[serde(default)]
    repair_from_base: bool,
    #[serde(default)]
    draft: DraftMode,
    #[serde(default)]
    diagnostics: ResponseDetail,
    #[serde(default)]
    receipt: ResponseDetail,
    #[serde(skip)]
    retargeted: Option<native::RetargetedCExamples>,
    edits: Vec<Request>,
}

#[derive(Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
enum ResponseDetail {
    #[default]
    Full,
    Summary,
}

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum DraftMode {
    #[default]
    #[serde(skip_deserializing)]
    Atomic,
    Keep,
    Resume,
    Discard,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Build {
    output: String,
    #[serde(default)]
    artifact: native::Artifact,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Deliver {
    revision: u32,
    call_policy: Option<CallPolicy>,
    public_migration: Option<PublicMigration>,
    edits: Vec<Request>,
    output: String,
    #[serde(default)]
    dry_run: bool,
    expected_preflight_sha256: Option<String>,
    selection: Option<ReleaseSelection>,
    preserve_from: Option<String>,
    baseline_evidence: Option<String>,
    allow_toolchain_change: Option<bool>,
    plan_from: Option<String>,
    #[serde(default)]
    revise_requirements: Vec<Id>,
    revise_requirements_for: Option<Id>,
    artifact: Option<native::DeliveryArtifact>,
    max_fold_buffer_bytes: Option<u32>,
    fold_lookup_budget_bytes: Option<u32>,
    fold_parallel_lanes: Option<u8>,
    #[serde(default)]
    export_library_evidence: bool,
    #[serde(default)]
    diagnostics: ResponseDetail,
    #[serde(default)]
    receipt: ResponseDetail,
}

impl Deliver {
    fn apply_release_policy(
        &mut self,
        policy: &crate::review::release_policy::Policy,
    ) -> Outcome<()> {
        use crate::review::release_policy::{conflict, pin};
        pin(&mut self.artifact, Some(&policy.artifact), "artifact")?;
        pin(
            &mut self.max_fold_buffer_bytes,
            policy.max_fold_buffer_bytes.as_ref(),
            "max_fold_buffer_bytes",
        )?;
        pin(
            &mut self.fold_lookup_budget_bytes,
            policy.fold_lookup_budget_bytes.as_ref(),
            "fold_lookup_budget_bytes",
        )?;
        pin(
            &mut self.fold_parallel_lanes,
            policy.fold_parallel_lanes.as_ref(),
            "fold_parallel_lanes",
        )?;
        pin(
            &mut self.preserve_from,
            policy.preserve_from.as_ref(),
            "preserve_from",
        )?;
        pin(
            &mut self.baseline_evidence,
            policy.baseline_evidence.as_ref(),
            "baseline_evidence",
        )?;
        pin(
            &mut self.allow_toolchain_change,
            Some(&policy.allow_toolchain_change),
            "allow_toolchain_change",
        )?;
        pin(&mut self.plan_from, policy.plan_from.as_ref(), "plan_from")?;
        pin(
            &mut self.revise_requirements_for,
            policy.revise_requirements_for.as_ref(),
            "revise_requirements_for",
        )?;
        if !self.revise_requirements.is_empty() {
            let mut requested = self.revise_requirements.clone();
            let mut expected = policy.revise_requirements.clone();
            requested.sort_unstable();
            expected.sort_unstable();
            if requested != expected {
                return Err(conflict("revise_requirements"));
            }
        }
        self.revise_requirements
            .clone_from(&policy.revise_requirements);
        Ok(())
    }
}

struct Publication<'a> {
    path: &'a Path,
    dry_run: bool,
    expected_preflight_sha256: Option<&'a str>,
    policy_sha256: Option<&'a str>,
    native_probe: Option<&'a native::release_probe::Approval>,
    native_headers: &'a [native::c_interface::approval::Approval],
    history_independent: &'a [Id],
    preserve_from: Option<&'a str>,
    baseline_evidence: Option<&'a str>,
    allow_toolchain_change: bool,
    plan_from: Option<&'a str>,
    revise_requirements: &'a BTreeSet<Id>,
    revise_requirements_for: Option<Id>,
    artifact: native::DeliveryArtifact,
    max_fold_buffer_bytes: Option<u32>,
    fold_options: native::FoldOptions,
    export_library_evidence: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Review {
    base: Option<String>,
    base_commit: Option<String>,
    baseline_evidence: Option<String>,
    #[serde(default)]
    allow_toolchain_change: bool,
    revision: Option<u32>,
    #[serde(default)]
    section: ReviewSection,
    #[serde(default, deserialize_with = "request_cursor")]
    after: Option<Id>,
    target: Option<Id>,
    base_predicate: Option<Id>,
    #[serde(default)]
    compare_baseline: bool,
    #[serde(default)]
    reuse: bool,
    #[serde(default)]
    example_scope: ExampleScope,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Recover {
    revision: Option<u32>,
    retain_example: Option<native::history_repair::Approval>,
    preserve_reference: Option<String>,
    #[serde(default)]
    repair_independent: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Describe {
    tool: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InspectCHeader {
    header: String,
    symbols: Vec<String>,
    release: Option<PipelineRelease>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PipelineRelease {
    output: String,
    preserve_from: String,
    example_entry: Option<Id>,
}

fn inspect_c_header(args: InspectCHeader, kernel: &Kernel) -> Outcome<Value> {
    let prototypes = native::c_interface::inspect(kernel.directory(), &args.header, &args.symbols)?;
    let graph = kernel.committed();
    let (choices, more) = crate::refactor::compatible_accumulators(graph, &prototypes);
    let mut response = json!({"prototypes":prototypes});
    if choices.is_empty() {
        return Ok(response);
    }
    let mut offer = json!({"accumulators":choices,"more":more});
    if let [choice] = choices.as_slice() {
        let pipelines: Vec<_> = args
            .symbols
            .into_iter()
            .map(|symbol| json!({"symbol":symbol}))
            .collect();
        let mut edit = json!({"op":"export_c_byte_pipelines","header":args.header,
                              "accumulator":choice.id,"pipelines":pipelines,"retained":true});
        if let Some(release) = args.release {
            output_path(kernel, &release.output)?;
            native::shared_library_name(OsStr::new(&release.output))?;
            let (commit, reference) = kernel.git_snapshot(&release.preserve_from)?;
            let entries = crate::refactor::pipeline_example_sources(graph, &reference, choice.id);
            let selected = release.example_entry.or_else(|| {
                (entries.len() == 1).then(|| *entries.first().expect("one old C entry"))
            });
            if let Some(entry) = selected.filter(|entry| entries.contains(entry)) {
                edit["example_source"] = json!({"commit":commit,"entry":entry});
                offer["candidate_call"] = json!({"tool":"deliver","arguments":{
                    "revision":graph.revision,"artifact":"dylib","output":release.output,
                    "preserve_from":commit,"receipt":"summary","diagnostics":"summary","edits":[edit]
                }});
            } else {
                offer["release"] = json!({"reference_commit":commit, "example_entries":entries.iter().take(PAGE)
                    .collect::<Vec<_>>(), "more":entries.len() > PAGE});
            }
        } else {
            let verify = graph.nodes.values().any(|node| {
                matches!(
                    node,
                    Node::Requirement {
                        expected_result: Some(_),
                        ..
                    } | Node::Requirement {
                        exit_code: Some(_),
                        ..
                    } | Node::Requirement {
                        preserve_result_from: Some(_),
                        ..
                    } | Node::Requirement {
                        postcondition: Some(_),
                        ..
                    }
                )
            });
            offer["candidate_call"] = json!({"tool":"apply","arguments":{
                "revision":graph.revision,"verify":verify,"receipt":"summary","edits":[edit]
            }});
        }
    }
    response["byte_pipeline"] = offer;
    Ok(response)
}

pub fn call(name: &str, args: Value, kernel: &mut Kernel) -> Option<Outcome<Value>> {
    use crate::native::equivalence::proof_receipt;
    let previous_hits = proof_receipt::hits();
    let mut result = match name {
        "overview" => with_args(args, |args| overview(args, kernel)),
        "alias_c_export" => with_args(args, |args| case_alias::alias(kernel, args)),
        "nodes" => with_args(args, |args| nodes(args, kernel)),
        "describe" => with_args(args, describe),
        "inspect_c_header" => with_args(args, |args| inspect_c_header(args, kernel)),
        "apply" => with_args(args, |args| apply(args, kernel, None)),
        "deliver" => with_args(args, |mut args: Deliver| {
            let release_policy = crate::review::release_policy::load()?;
            if let Some(policy) = &release_policy {
                args.apply_release_policy(&policy.fields)?;
            }
            if let Some(digest) = &args.expected_preflight_sha256
                && (args.dry_run
                    || release_policy.is_none()
                    || digest.len() != 64
                    || !digest
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "use a lowercase SHA-256 from a release preflight to publish under a host release policy",
                ));
            }
            let artifact = args.artifact.unwrap_or_default();
            if !artifact.valid_fold_buffer_cap(args.max_fold_buffer_bytes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "max_fold_buffer_bytes requires an executable and 1 to {BYTE_LIMIT} bytes"
                    ),
                ));
            }
            if !artifact.valid_fold_lookup_budget(args.fold_lookup_budget_bytes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "fold_lookup_budget_bytes requires an executable",
                ));
            }
            if !artifact.valid_fold_parallel_lanes(args.fold_parallel_lanes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "fold_parallel_lanes requires an executable and 1 to {} lanes",
                        native::fold_parallel::MAX_LANES
                    ),
                ));
            }
            let allow_toolchain_change = args.allow_toolchain_change.unwrap_or_default();
            if allow_toolchain_change && args.baseline_evidence.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "allow_toolchain_change requires an approved baseline_evidence file",
                ));
            }
            if args.export_library_evidence && !matches!(artifact, native::DeliveryArtifact::Dylib)
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "library evidence requires artifact:dylib",
                ));
            }
            if args.baseline_evidence.is_some() && args.preserve_from.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "baseline evidence requires an approved preserve_from commit",
                ));
            }
            let revisions = BTreeSet::from_iter(args.revise_requirements.iter().copied());
            if revisions.len() != args.revise_requirements.len()
                || revisions.len() > MAX_REQUIREMENT_REVISIONS
                || (!revisions.is_empty() && args.revise_requirements_for.is_some())
                || ((!revisions.is_empty() || args.revise_requirements_for.is_some())
                    && (args.preserve_from.is_none() || args.plan_from.is_none()))
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "with preserve_from and plan_from, choose up to {MAX_REQUIREMENT_REVISIONS} distinct revise_requirements IDs or one revise_requirements_for target"
                    ),
                ));
            }
            let path = output_path(kernel, &args.output)?;
            match std::fs::symlink_metadata(&path) {
                Ok(_) => {
                    return Err(failure(
                        "output_exists",
                        None,
                        "choose a new executable filename",
                    ));
                }
                Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                    return Err(failure("output_failed", None, error.to_string()));
                }
                Err(_) => {}
            }
            let edits = Apply {
                revision: args.revision,
                call_policy: args.call_policy,
                public_migration: args.public_migration,
                verify: true,
                reuse: false,
                repair_from_base: false,
                draft: DraftMode::Atomic,
                diagnostics: args.diagnostics,
                receipt: args.receipt,
                retargeted: None,
                edits: args.edits,
            };
            let publication = Publication {
                path: &path,
                dry_run: args.dry_run,
                expected_preflight_sha256: args.expected_preflight_sha256.as_deref(),
                policy_sha256: release_policy.as_ref().map(|policy| policy.sha256.as_str()),
                native_probe: release_policy
                    .as_ref()
                    .and_then(|policy| policy.fields.native_probe.as_ref()),
                native_headers: release_policy
                    .as_ref()
                    .map_or(&[], |policy| policy.fields.native_headers.as_slice()),
                history_independent: release_policy
                    .as_ref()
                    .map_or(&[], |policy| policy.fields.history_independent.as_slice()),
                preserve_from: args.preserve_from.as_deref(),
                baseline_evidence: args.baseline_evidence.as_deref(),
                allow_toolchain_change,
                plan_from: args.plan_from.as_deref(),
                revise_requirements: &revisions,
                revise_requirements_for: args.revise_requirements_for,
                artifact,
                max_fold_buffer_bytes: args.max_fold_buffer_bytes,
                fold_options: native::FoldOptions {
                    lookup_budget: args.fold_lookup_budget_bytes,
                    max_lanes: args.fold_parallel_lanes,
                },
                export_library_evidence: args.export_library_evidence,
            };
            if let Some(selection) = args.selection {
                return select_release(kernel, edits, publication, selection);
            }
            apply(edits, kernel, Some(publication))
        }),
        "build" => with_args(args, |args| build(args, kernel)),
        "verify" => with_args(args, |args| match args {
            VerificationRequest::ApiCase { api_case } => api_usage::observe_case(kernel, api_case),
            VerificationRequest::Saved(saved) => verify(kernel, saved),
        }),
        "review" => with_args(args, |args: Review| {
            if args.allow_toolchain_change && args.baseline_evidence.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "allow_toolchain_change requires an approved baseline_evidence file",
                ));
            }
            if args.reuse && args.base_commit.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "review reuse requires a Git base_commit",
                ));
            }
            let baseline = match (args.base.as_deref(), args.base_commit.as_deref()) {
                (Some(name), None) => Baseline::Snapshot(name),
                (None, Some(reference)) => Baseline::Git(reference),
                _ => {
                    return Err(failure(
                        "invalid_arguments",
                        None,
                        "select base or base_commit",
                    ));
                }
            };
            kernel.review(
                baseline,
                args.revision,
                Projection {
                    section: args.section,
                    after: args.after,
                    target: args.target,
                    base_predicate: args.base_predicate,
                    compare_baseline: args.compare_baseline,
                    reuse: args.reuse,
                    example_scope: args.example_scope,
                },
                args.baseline_evidence.as_deref(),
                args.allow_toolchain_change,
            )
        }),
        "recover" => with_args(args, |args: Recover| {
            let receipt = kernel.recover(
                args.revision,
                args.retain_example.as_ref(),
                args.preserve_reference.as_deref(),
                args.repair_independent,
            )?;
            Ok(json!(receipt))
        }),
        _ => return None,
    };
    let hits = proof_receipt::hits() - previous_hits;
    if hits != 0
        && let Ok(Value::Object(response)) = &mut result
        && let Some(approval) = proof_receipt::approval()
    {
        response.insert("reused_solver_checks".into(), json!(hits));
        response.insert("approved_proof_receipt_sha256".into(), json!(approval));
    }
    Some(result)
}

fn describe(args: Describe) -> Outcome<Value> {
    let Some(name) = args.tool else {
        return Ok(json!({"nodes": NODE_GUIDE.trim()}));
    };
    let mut catalog = tools(Catalog::Full);
    let tool = catalog
        .as_array_mut()
        .expect("the catalog is an array")
        .iter_mut()
        .find(|tool| tool["name"] == name)
        .ok_or_else(|| failure("unknown_tool", None, name.clone()))?;
    Ok(std::mem::take(tool))
}

fn with_args<T: serde::de::DeserializeOwned>(
    args: Value,
    handler: impl FnOnce(T) -> Outcome<Value>,
) -> Outcome<Value> {
    let decoded = serde_json::from_value(args)
        .map_err(|error| failure("invalid_arguments", None, error.to_string()))?;
    handler(decoded)
}

fn overview(args: Overview, kernel: &Kernel) -> Outcome<Value> {
    if args.names.len() > MAX_NAMES {
        return Err(failure(
            "too_many_names",
            None,
            format!("request at most {MAX_NAMES} names"),
        ));
    }
    if args.for_call.is_some()
        && (args.view != Some(OverviewView::PublicApi)
            || args.case.is_some()
            || args.case_decision
            || args.after.is_some()
            || args.include_file_effects
            || args.include_file_paths
            || args.file_effect.is_some())
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "for_call requires public_api and evaluates the entire selector by signature and file policy",
        ));
    }
    let public_api = args.view.is_some();
    let c_api = args.view == Some(OverviewView::PublicCApi);
    if args.case.is_some() && !public_api {
        return Err(failure(
            "invalid_arguments",
            None,
            "case requires a public API view",
        ));
    }
    if args.case_decision && (args.case.is_none() || args.after.is_some()) {
        return Err(failure(
            "invalid_arguments",
            None,
            "case_decision requires a case and evaluates the entire selector without a cursor",
        ));
    }
    if public_api
        && ((args.names.is_empty() && args.module.is_none() && args.file_effect.is_none())
            || args.include_nodes
            || args.include_node_guide)
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "API views need names, a module, or a file effect filter and exclude bodies and node guides",
        ));
    }
    let names: BTreeSet<_> = args.names.iter().map(String::as_str).collect();
    let graph = kernel.committed();
    let module = args
        .module
        .as_ref()
        .map(|module| resolve_module(graph, module))
        .transpose()?;
    let memberships = graph.function_memberships();
    let after = cursor(args.after)?;
    let effects =
        (args.include_file_effects || args.include_file_paths || args.file_effect.is_some())
            .then(|| EffectIndex::build(graph, args.include_file_paths));
    let roots_only = names.is_empty() && module.is_none() && args.file_effect.is_none();
    let matches_scope = |function, name: &str| {
        let member = memberships.get(&function);
        (names.is_empty() || names.contains(name))
            && (!roots_only || member.is_none())
            && (!public_api || member.is_some_and(|m| m.exported))
            && module.is_none_or(|module| member.is_some_and(|m| m.module == module))
            && args.file_effect.is_none_or(|effect| {
                effects
                    .as_ref()
                    .is_some_and(|index| index.effect(function, effect).is_some())
            })
    };
    let add_effects = |function, summary: &mut Value| {
        if let Some(index) = &effects {
            summary["file_effects"] = json!(index.report(function));
            if let Some(paths) = &index.paths {
                summary["file_paths"] = json!({
                    "read":paths.page(function, FileEffect::Read),
                    "write":paths.page(function, FileEffect::Write),
                });
            }
        }
    };
    let summarize = |id, node: &Node| {
        let summary = match node {
            Node::Function {
                name,
                returns,
                params,
                ..
            } if !c_api && matches_scope(id, name) => {
                let mut value = json!({
                    "id":id,"kind":"function","name":name,"returns":returns,"parameter_count":params.len()
                });
                add_effects(id, &mut value);
                if let Some(member) = memberships.get(&id) {
                    value["module"] = json!(member.module);
                    value["exported"] = json!(member.exported);
                }
                value
            }
            Node::CExport {
                symbol, function, ..
            } if c_api && matches_scope(*function, symbol) => {
                let mut value = json!(node);
                value["id"] = json!(id);
                add_effects(*function, &mut value);
                value
            }
            Node::CExport { .. }
            | Node::CImport { .. }
            | Node::CResource { .. }
            | Node::NativeArchive { .. }
                if roots_only =>
            {
                let mut value = json!(node);
                value["id"] = json!(id);
                value
            }
            Node::Module {
                name,
                functions,
                exports,
            } if roots_only => json!({
                "id":id,"kind":"module","name":name,"function_count":functions.len(),
                "export_count":exports.len()
            }),
            Node::RecordType { name, fields } if roots_only => json!({
                "id":id,"kind":"record_type","name":name,"field_count":fields.len()
            }),
            Node::Requirement {
                retained,
                preserve_result_from,
                postcondition,
                ..
            } if roots_only => {
                let mut summary = json!({"id":id,"kind":"requirement"});
                if *retained {
                    summary["retained"] = json!(true);
                }
                if preserve_result_from.is_some() {
                    summary["result_equivalence"] = json!(true);
                }
                if postcondition.is_some() {
                    summary["postcondition"] = json!(true);
                }
                summary
            }
            _ => return None,
        };
        Some((id, summary))
    };
    if args.case_decision || args.for_call.is_some() {
        let mut missing = names.clone();
        let candidates: Vec<_> = graph
            .nodes
            .iter()
            .filter_map(|(&id, node)| {
                let (function, name) = match node {
                    Node::Function { name, .. } if !c_api => (id, name),
                    Node::CExport {
                        function, symbol, ..
                    } if c_api => (*function, symbol),
                    _ => return None,
                };
                if !matches_scope(function, name) {
                    return None;
                }
                missing.remove(name.as_str());
                Some(id)
            })
            .collect();
        if let Some(name) = missing.first() {
            return Err(failure(
                "name_not_found",
                module,
                format!("no public API matching {:.80} in the selected scope", name),
            ));
        }
        if let Some(context) = args.for_call {
            return api_usage::call_compatibility(graph, &memberships, candidates, context);
        }
        return api_usage::decision(
            graph,
            &memberships,
            candidates,
            args.case.expect("case was validated"),
            |id| {
                summarize(id, &graph.nodes[&id])
                    .expect("selected API has a summary")
                    .1
            },
        );
    }
    let mut roots: Vec<_> = graph
        .nodes
        .range(after)
        .filter_map(|(&id, node)| summarize(id, node))
        .take(PAGE + 1)
        .collect();
    let next = page(&mut roots);
    if public_api {
        return api_usage::project(graph, &memberships, roots, next, c_api, args.case);
    }
    let mut result = json!({"revision":graph.revision,"entry":graph.entry,"next_id":graph.next_id,
        "node_count":graph.nodes.len(),"next_after":next});
    if args.include_nodes {
        include_overview_nodes(graph, &roots, &mut result);
    } else if !names.is_empty() {
        let mut budget = OVERVIEW_PARAMETER_BYTES;
        for (id, summary) in &mut roots {
            let Node::Function { params, .. } = &graph.nodes[id] else {
                continue;
            };
            if let Some((parameters, bytes)) = overview_parameters(graph, params, budget) {
                summary["parameters"] = Value::Array(parameters);
                budget -= bytes;
            }
        }
    }
    result["roots"] = Value::Array(roots.into_iter().map(|(_, root)| root).collect());
    if args.include_node_guide {
        result["node_guide"] = json!(NODE_GUIDE.trim());
    }
    Ok(result)
}

fn overview_parameters(graph: &Graph, params: &[Id], budget: usize) -> Option<(Vec<Value>, usize)> {
    let mut bytes = b",\"parameters\":[]".len();
    if bytes > budget {
        return None;
    }
    let mut parameters = Vec::new();
    for id in params {
        let Node::Parameter { name, ty } = &graph.nodes[id] else {
            unreachable!("a committed function has only parameter nodes in params");
        };
        if name.len() > budget - bytes {
            return None;
        }
        let parameter = json!({"name":name,"type":ty});
        bytes += parameter.to_string().len() + usize::from(!parameters.is_empty());
        if bytes > budget {
            return None;
        }
        parameters.push(parameter);
    }
    Some((parameters, bytes))
}

fn include_overview_nodes(graph: &Graph, roots: &[(Id, Value)], result: &mut Value) {
    let mut nodes = Map::new();
    let mut included = Vec::new();
    let mut remaining_bytes = OVERVIEW_NODE_BYTES - 2; // exclude the outer braces
    let mut omitted = false;
    for &(root, _) in roots {
        let separator = usize::from(!nodes.is_empty());
        let byte_limit = remaining_bytes + 2 - separator;
        if let Some((mut subtree, bytes)) = bounded_root(graph, root, byte_limit) {
            remaining_bytes -= bytes - 2 + separator;
            nodes.append(&mut subtree);
            included.push(root);
        } else {
            omitted = true;
        }
    }
    if omitted {
        result["nodes_omitted"] = json!("byte_limit");
        if !included.is_empty() {
            result["partial"] = json!({"roots":included, "nodes":nodes});
        }
    } else {
        result["nodes"] = Value::Object(nodes);
    }
}

fn bounded_root(graph: &Graph, root: Id, byte_limit: usize) -> Option<(Map<String, Value>, usize)> {
    let mut bytes = [0; OVERVIEW_NODE_BYTES];
    let mut buffer = &mut bytes[..byte_limit];
    let mut serializer = serde_json::Serializer::new(&mut buffer);
    let mut map = serializer.serialize_map(None).ok()?;
    let mut pending = vec![root];
    while let Some(id) = pending.pop() {
        let node = &graph.nodes[&id];
        // Serialize before queuing children. Their IDs are already part of the bounded output.
        map.serialize_entry(&id, node).ok()?;
        node.children(|child, _| pending.push(child));
    }
    map.end().ok()?;
    let used = byte_limit - buffer.len();
    let subtree =
        serde_json::from_slice(&bytes[..used]).expect("serialized SPG nodes are valid JSON");
    Some((subtree, used))
}

fn node_view(node: &Node, file_sizes_only: bool) -> Value {
    let Node::Requirement {
        retained,
        preserve_reference,
        preserve_result_from,
        postcondition,
        statement,
        targets,
        inputs,
        exit_code,
        files,
        delegation,
        allowed_file_effects,
        file_read_limits,
        forbid_calls,
        parameter_flow,
        expected_result,
        substitute,
    } = node
    else {
        return json!(node);
    };
    if !file_sizes_only
        || (files.is_none() && !inputs.iter().any(|input| input.ty().is_borrowed_bytes()))
    {
        return json!(node);
    }
    let mut view =
        json!({"kind":"requirement","statement":statement,"targets":targets,"exit_code":exit_code});
    if let Some(files) = files {
        let setup: BTreeMap<_, _> = files
            .setup
            .iter()
            .map(|(name, value)| (name, value.len()))
            .collect();
        let expect: BTreeMap<_, _> = files
            .expect
            .iter()
            .map(|(name, value)| (name, value.as_ref().map(|bytes| bytes.len())))
            .collect();
        view["file_sizes"] = json!({"setup":setup,"expect":expect});
    }
    if let Some(spec) = delegation {
        view["delegation"] = json!(spec);
    }
    if let Some(scope) = forbid_calls {
        view["forbid_calls"] = json!(scope);
    }
    if let Some(flow) = parameter_flow {
        view["parameter_flow"] = json!(flow);
    }
    if let Some(allowed) = allowed_file_effects {
        view["allowed_file_effects"] = json!(allowed);
    }
    if let Some(limits) = file_read_limits {
        view["file_read_limits"] = json!(limits);
    }
    if let Some(expected) = expected_result {
        view["expected_result"] = json!(expected);
    }
    if let Some(spec) = substitute {
        view["substitute"] = json!(spec);
    }
    if *retained {
        view["retained"] = json!(true);
    }
    if *preserve_reference {
        view["preserve_reference"] = json!(true);
    }
    if let Some(commit) = preserve_result_from {
        view["preserve_result_from"] = json!(commit);
    }
    if let Some(condition) = postcondition {
        view["postcondition"] = json!(condition);
    }
    if !inputs.is_empty() {
        view["inputs"] = json!(
            inputs
                .iter()
                .map(|input| match input {
                    Input::Bytes(bytes) => json!({"byte_count":bytes.len()}),
                    Input::Output { output } if output.expected.is_none() => {
                        json!({"output_bytes":output.initial.len(),"output_checked":false})
                    }
                    Input::Output { output } => json!({"output_bytes":output.initial.len()}),
                    other => json!(other),
                })
                .collect::<Vec<_>>()
        );
    }
    view
}

fn node_row(id: Id, node: &Node, file_sizes_only: bool) -> Value {
    let mut row = json!({"id":id});
    row["node"] = node_view(node, file_sizes_only);
    row
}

fn nodes(args: Nodes, kernel: &Kernel) -> Outcome<Value> {
    if args.ids.len() > MAX_NODES {
        return Err(failure(
            "too_many_nodes",
            None,
            format!("request at most {MAX_NODES} IDs"),
        ));
    }
    if args.subtree.is_some() && (args.incoming_to.is_some() || args.subtrees.is_some()) {
        return Err(failure(
            "invalid_arguments",
            None,
            "use subtrees to combine subtree and incoming queries",
        ));
    }
    if (args.max_depth.is_some() || args.matching.is_some()) && args.subtree.is_none() {
        return Err(failure(
            "invalid_arguments",
            None,
            "max_depth and matching require subtree at the top level",
        ));
    }
    if (args.incoming_context || args.incoming_kind.is_some()) && args.incoming_to.is_none() {
        return Err(failure(
            "invalid_arguments",
            None,
            "incoming_context and incoming_kind require incoming_to",
        ));
    }
    let paged = args.incoming_to.is_some() || args.subtree.is_some();
    if !paged && (args.after.is_some() || (args.ids.is_empty() && args.subtrees.is_none())) {
        return Err(failure(
            "invalid_arguments",
            None,
            "provide a node selection; top-level after pages subtree or incoming_to",
        ));
    }
    if let Some(queries) = &args.subtrees
        && !(1..=MAX_SUBTREES).contains(&queries.len())
    {
        return Err(failure(
            "invalid_subtree_count",
            None,
            format!("request 1 to {MAX_SUBTREES} subtrees"),
        ));
    }
    let subtree_budget = args.subtree_limit.unwrap_or(SUBTREE_PAGE);
    if let Some(limit) = args.subtree_limit {
        let root_count = args.subtrees.as_ref().map_or(1, Vec::len);
        if args.subtree.is_none() && args.subtrees.is_none() {
            return Err(failure(
                "invalid_arguments",
                None,
                "subtree_limit requires subtree or subtrees",
            ));
        }
        if !(root_count..=MAX_SUBTREE_PAGE).contains(&limit) {
            return Err(failure(
                "invalid_subtree_limit",
                None,
                format!("subtree_limit must be between {root_count} and {MAX_SUBTREE_PAGE}"),
            ));
        }
    }
    if args.draft && (args.subtrees.is_some() || paged) {
        return Err(failure(
            "invalid_arguments",
            None,
            "draft node queries need an explicit list of IDs",
        ));
    }
    let after = cursor(args.after)?;
    let graph = if args.draft {
        kernel.draft()?
    } else {
        kernel.committed()
    };
    let read = |id| {
        graph
            .nodes
            .get(&id)
            .ok_or_else(|| failure("missing_node", id, "node does not exist"))
    };
    let mut selected = Vec::with_capacity(args.ids.len());
    for id in args.ids {
        selected.push(node_row(id, read(id)?, args.file_sizes_only));
    }
    let mut incoming = None;
    if let Some(target) = args.incoming_to {
        read(target)?;
        let mut neighbors: Vec<_> = graph
            .nodes
            .range(after)
            .filter_map(|(&id, node)| {
                let edge = incoming_edge(target, node)?;
                args.incoming_kind
                    .is_none_or(|kind| edge == kind)
                    .then_some((id, edge))
            })
            .take(PAGE + 1)
            .collect();
        let next = page(&mut neighbors);
        let parents = if args.incoming_context && !neighbors.is_empty() {
            let sources: BTreeSet<_> = neighbors.iter().map(|(id, _)| *id).collect();
            let mut parents = BTreeMap::new();
            for (&id, node) in &graph.nodes {
                node.children(|child, _| {
                    if sources.contains(&child) {
                        parents.insert(child, id);
                    }
                });
            }
            parents
        } else {
            BTreeMap::new()
        };
        let sources: Vec<_> = neighbors
            .into_iter()
            .map(|(id, kind)| {
                let mut source = json!({"id":id,"kind":kind});
                if args.incoming_context {
                    source["node"] = node_view(&graph.nodes[&id], args.file_sizes_only);
                    source["parent"] = json!(parents.get(&id).map(|&parent| {
                        node_row(parent, &graph.nodes[&parent], args.file_sizes_only)
                    }));
                }
                source
            })
            .collect();
        incoming = Some(json!({"target":target,"sources":sources,"next_after":next}));
    }
    let one_subtree = if let Some(root) = args.subtree {
        read(root)?;
        let query = Subtree {
            root,
            after: args.after,
            max_depth: args.max_depth,
            matching: args.matching,
        };
        let items = subtree_items(graph, &query, subtree_budget)?;
        Some(subtree_page(
            graph,
            &query,
            items,
            subtree_budget,
            args.file_sizes_only,
        ))
    } else {
        None
    };
    let mut result = json!({"revision":graph.revision,"nodes":selected,"incoming":incoming,"subtree":one_subtree});
    if args.draft {
        result["draft"] = json!(true);
    }
    if let Some(queries) = args.subtrees {
        let mut selections = Vec::with_capacity(queries.len());
        for query in &queries {
            read(query.root)?;
            cursor(query.after)?;
            selections.push(subtree_items(graph, query, subtree_budget)?);
        }
        let limits = if args.subtree_limit.is_some() {
            distribute_subtree_budget(&selections, subtree_budget)
        } else {
            vec![subtree_budget / queries.len(); queries.len()]
        };
        let mut pages = Vec::with_capacity(queries.len());
        for ((query, items), limit) in queries.iter().zip(selections).zip(limits) {
            pages.push(subtree_page(
                graph,
                query,
                items,
                limit,
                args.file_sizes_only,
            ));
        }
        result["subtrees"] = json!(pages);
    }
    Ok(result)
}

struct SubtreeItem {
    id: Id,
    parent: Option<Id>,
}

fn subtree_items(graph: &Graph, query: &Subtree, budget: usize) -> Outcome<Vec<SubtreeItem>> {
    if query.max_depth.is_some_and(|depth| depth > MAX_DEPTH) {
        return Err(failure(
            "invalid_subtree_depth",
            query.root,
            format!("max_depth must be between 0 and {MAX_DEPTH}"),
        ));
    }
    let mut pending = vec![(query.root, None, 0)];
    let mut contained = Vec::new();
    while let Some((id, parent, depth)) = pending.pop() {
        let node = &graph.nodes[&id];
        if query.after.is_none_or(|after| id > after)
            && query
                .matching
                .as_ref()
                .is_none_or(|matching| matching.includes(node))
        {
            contained.push(SubtreeItem { id, parent });
        }
        if query.max_depth.is_none_or(|limit| depth < limit) {
            node.children(|child, _| pending.push((child, Some(id), depth + 1)));
        }
    }
    contained.sort_unstable_by_key(|item| item.id);
    contained.truncate(budget + 1);
    Ok(contained)
}

fn distribute_subtree_budget(id_lists: &[Vec<SubtreeItem>], mut budget: usize) -> Vec<usize> {
    let mut indices: Vec<_> = (0..id_lists.len()).collect();
    indices.sort_unstable_by_key(|&index| (id_lists[index].len(), index));
    let mut limits = vec![0; id_lists.len()];
    // Allocate the smallest pages first so unused capacity passes to the remaining roots.
    for (allocated, index) in indices.into_iter().enumerate() {
        let share = budget / (id_lists.len() - allocated);
        limits[index] = share.min(id_lists[index].len());
        budget -= limits[index];
    }
    limits
}

fn subtree_page(
    graph: &Graph,
    query: &Subtree,
    contained: Vec<SubtreeItem>,
    page_size: usize,
    file_sizes_only: bool,
) -> Value {
    let next = (contained.len() > page_size).then(|| contained[page_size - 1].id);
    let nodes: Vec<_> = contained
        .into_iter()
        .take(page_size)
        .map(|SubtreeItem { id, parent }| {
            let mut row = node_row(id, &graph.nodes[&id], file_sizes_only);
            if query.matching.is_some() {
                row["parent"] =
                    json!(parent.map(|id| node_row(id, &graph.nodes[&id], file_sizes_only)));
            }
            row
        })
        .collect();
    json!({"root":query.root,"nodes":nodes,"next_after":next})
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum IncomingKind {
    Binding,
    AcquireBorrow,
    AcquireScope,
    ReleaseResult,
    CExport,
    Call,
    Requirement,
    Type,
    Field,
    Containment,
}

impl IncomingKind {
    const ALL: [Self; 10] = [
        Self::Binding,
        Self::AcquireBorrow,
        Self::AcquireScope,
        Self::ReleaseResult,
        Self::CExport,
        Self::Call,
        Self::Requirement,
        Self::Type,
        Self::Field,
        Self::Containment,
    ];
}

fn incoming_edge(target: Id, node: &Node) -> Option<IncomingKind> {
    match node {
        Node::Read { binding } | Node::Set { binding, .. } if *binding == target => {
            return Some(IncomingKind::Binding);
        }
        Node::CResource {
            acquire_borrow: Some(borrow),
            ..
        } if borrow.resource == target => return Some(IncomingKind::AcquireBorrow),
        Node::WithCResource {
            acquire_scope: Some(owner),
            ..
        } if *owner == target => return Some(IncomingKind::AcquireScope),
        Node::WithCResource {
            release_result: Some(binding),
            ..
        } if *binding == target => {
            return Some(IncomingKind::ReleaseResult);
        }
        Node::LoadElement { array, .. }
        | Node::StoreElement { array, .. }
        | Node::ArrayLen { array }
            if *array == target =>
        {
            return Some(IncomingKind::Binding);
        }
        Node::ByteAt { buffer, .. }
        | Node::ByteLen { buffer }
        | Node::AppendRepeatedByte { buffer, .. }
        | Node::AppendByte { buffer, .. }
        | Node::AppendI32 { buffer, .. }
        | Node::SaveBytes { buffer, .. }
            if *buffer == target =>
        {
            return Some(IncomingKind::Binding);
        }
        Node::CExport { function, .. } if *function == target => {
            return Some(IncomingKind::CExport);
        }
        Node::Call { function, .. } if *function == target => return Some(IncomingKind::Call),
        Node::Requirement { .. } => {
            let mut referenced = false;
            node.dependencies(|id| referenced |= id == target);
            return referenced.then_some(IncomingKind::Requirement);
        }
        Node::RecordValue { record, .. } if *record == target => return Some(IncomingKind::Type),
        Node::RecordValue { fields, .. } if fields.iter().any(|entry| entry.field == target) => {
            return Some(IncomingKind::Field);
        }
        Node::RecordGet { field, .. } if *field == target => return Some(IncomingKind::Field),
        _ if node.declared_type() == Some(Type::Record(target)) => return Some(IncomingKind::Type),
        _ => {}
    }
    let mut matches = false;
    node.children(|child, _| matches |= child == target);
    matches.then_some(IncomingKind::Containment)
}

fn request_cursor<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<Id>, D::Error> {
    let Some(id) = Option::<Id>::deserialize(deserializer)? else {
        return Err(serde::de::Error::custom(
            "omit after for the first page. A null next_after ends pagination",
        ));
    };
    Ok(Some(id))
}

fn cursor(after: Option<Id>) -> Outcome<(std::ops::Bound<Id>, std::ops::Bound<Id>)> {
    match after {
        Some(Id(0)) => Err(failure(
            "invalid_arguments",
            None,
            "cursor must be a positive ID",
        )),
        Some(id) => Ok((Excluded(id), Unbounded)),
        None => Ok((Unbounded, Unbounded)),
    }
}

fn page<T>(items: &mut Vec<(Id, T)>) -> Option<Id> {
    if items.len() > PAGE {
        items.pop();
        return items.last().map(|(id, _)| *id);
    }
    None
}

fn apply(args: Apply, kernel: &mut Kernel, publication: Option<Publication<'_>>) -> Outcome<Value> {
    apply_checked(args, kernel, publication, |_, _| Ok(()))
}

fn apply_checked(
    args: Apply,
    kernel: &mut Kernel,
    publication: Option<Publication<'_>>,
    check: impl FnOnce(&Kernel, &mut Value) -> Outcome<()>,
) -> Outcome<Value> {
    let mode = args.draft;
    if matches!(mode, DraftMode::Resume | DraftMode::Discard)
        && (args.verify
            || args.reuse
            || args.repair_from_base
            || args.call_policy.is_some()
            || args.public_migration.is_some())
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "a held draft uses the checks provided with its initial edit",
        ));
    }
    if mode == DraftMode::Discard {
        if !args.edits.is_empty() {
            return Err(failure(
                "invalid_edit_count",
                None,
                "discard requires an empty edit list",
            ));
        }
        kernel.resume_checks(args.revision)?;
        kernel.rollback()?;
        return Ok(json!({"revision":args.revision,"discarded":true}));
    }
    let edits_empty = args.edits.is_empty();
    if (edits_empty && publication.is_none() && mode != DraftMode::Resume)
        || args.edits.len() > MAX_EDITS
    {
        return Err(failure(
            "invalid_edit_count",
            None,
            format!("send 1 to {MAX_EDITS} edits"),
        ));
    }
    if args
        .edits
        .iter()
        .any(|edit| matches!(edit, Request::PlanCBytePipeline(_)))
        && (args.edits.len() != 1
            || publication.is_some()
            || mode != DraftMode::Atomic
            || args.verify)
    {
        return Err(failure(
            "invalid_pipeline_plan",
            None,
            "prepare a byte pipeline plan as a sole apply edit, then approve it before delivery",
        ));
    }
    let completes_with_examples = match args.edits.split_last() {
        Some((
            Request::CompleteCall { function, .. } | Request::CompleteAffine { function, .. },
            preceding,
        )) => preceding
            .iter()
            .all(|edit| is_direct_acceptance_example(edit, *function)),
        _ => false,
    };
    let restores_fields = matches!(args.edits.as_slice(), [Request::RestoreResultFields { .. }]);
    let verified_edit = restores_fields
        || completes_with_examples
        || matches!(
            args.edits.as_slice(),
            [Request::RepairLiteral {}
                | Request::RepairFromSnapshot { .. }
                | Request::MergeLiterals { .. }
                | Request::CompleteDispatch { .. }]
        );
    if verified_edit && mode != DraftMode::Atomic {
        return Err(failure(
            "invalid_arguments",
            None,
            "a verified repair or merge runs as a standalone atomic edit",
        ));
    }
    if args.reuse && (!args.verify || verified_edit) {
        return Err(failure(
            "invalid_arguments",
            None,
            "reuse requires verify:true on ordinary structural edits",
        ));
    }
    if args.repair_from_base && (!args.verify || verified_edit) {
        return Err(failure(
            "invalid_arguments",
            None,
            "repair_from_base requires verify:true on ordinary structural edits",
        ));
    }
    for (index, edit) in args.edits.iter().enumerate() {
        if !verified_edit
            && !matches!(
                edit,
                Request::Insert { .. }
                    | Request::Replace { .. }
                    | Request::Remove { .. }
                    | Request::SetEntry { .. }
                    | Request::SetRequirementRetained { .. }
                    | Request::ExportFunction { .. }
                    | Request::DeriveExample(_)
                    | Request::DeriveCompatibilityPredicate(_)
                    | Request::InheritReferenceExamples(_)
                    | Request::EnforceFilePolicy { .. }
                    | Request::EnforceCallScope { .. }
                    | Request::EnforceParameterFlow { .. }
                    | Request::ImplementDelegation { .. }
                    | Request::ImplementFileReductions(_)
                    | Request::ExtractParameter { .. }
                    | Request::PropagateParameter(_)
                    | Request::ChangeCallArgument(_)
                    | Request::IntroduceVariant(_)
                    | Request::PackParameters(_)
                    | Request::ExposeReturnDetails(_)
                    | Request::BindCArgument(_)
                    | Request::InheritCExamples { .. }
                    | Request::ImportCHeader { .. }
                    | Request::UpdateNativeArchive { .. }
                    | Request::ExportCHeader { .. }
                    | Request::DeclareCContracts { .. }
                    | Request::RetainCObservations { .. }
                    | Request::ExportCBytePipelines(_)
                    | Request::PlanCBytePipeline(_)
            )
        {
            let mut diagnostics = failure(
                "invalid_edit",
                None,
                "expected a supported structural edit or a sole verified synthesis, repair, or merge edit; see describe for the complete schema",
            );
            diagnostics[0].edit = Some(index);
            return Err(diagnostics);
        }
    }
    let checks = if mode == DraftMode::Resume {
        kernel.resume_checks(args.revision)?
    } else {
        let checks = EditChecks {
            verify: args.verify,
            reuse: args.reuse,
            repair_from_base: args.repair_from_base,
            policy: args.call_policy,
            migration: args
                .public_migration
                .or_else(|| match args.edits.as_slice() {
                    [Request::IntroduceVariant(spec)] => Some(spec.clone()),
                    _ => None,
                }),
        };
        if mode == DraftMode::Keep {
            kernel.begin_held(args.revision, checks.clone())?;
        } else {
            kernel.begin(args.revision)?;
        }
        checks
    };
    let mut applied = 0;
    let mut result = (|| {
        let mut response = json!({});
        let mut inserted = Vec::new();
        let mut refactorings = Vec::new();
        for (index, edit) in args.edits.into_iter().enumerate() {
            match execute(edit, kernel) {
                Ok(result) => {
                    applied += 1;
                    if let Some(id) = result.get("id") {
                        inserted.push(json!({"edit":index,"id":id}));
                    }
                    if verified_edit {
                        response = result;
                        continue;
                    }
                    if result.get("updated_calls").is_some()
                        || result.get("routed_file_operations").is_some()
                        || result.get("implemented_wrappers").is_some()
                        || result.get("implemented_file_reductions").is_some()
                        || result.get("legacy_field").is_some()
                        || result.get("inherited_examples").is_some()
                        || result.get("delegation_requirement").is_some()
                        || result.get("declared_imports").is_some()
                        || result.get("checked_import_symbols").is_some()
                        || result.get("propagated_parameter").is_some()
                        || result.get("parameter_flow_repair").is_some()
                        || result.get("declared_exports").is_some()
                        || result.get("exported_function").is_some()
                        || result.get("declared_contracts").is_some()
                        || result.get("retained_c_observations").is_some()
                        || result.get("pipeline_plan").is_some()
                    {
                        let mut summary = result.clone();
                        summary["edit"] = json!(index);
                        refactorings.push(summary);
                    }
                }
                Err(mut diagnostics) => {
                    for diagnostic in &mut diagnostics {
                        diagnostic.edit = Some(index);
                    }
                    return Err(diagnostics);
                }
            }
        }
        response["inserted"] = json!(inserted);
        if !refactorings.is_empty() {
            response["refactorings"] = json!(refactorings);
        }
        let (commit, binary) = if let Some(publication) = &publication {
            let StagedRelease {
                release,
                binary,
                library_evidence,
                verified_requirements,
            } = stage_release(kernel, &checks, publication, !edits_empty)?;
            response["verified_requirements"] = json!(verified_requirements);
            let diff = kernel.diff(None)?;
            match args.receipt {
                ResponseDetail::Full => response["changes"] = json!(diff),
                ResponseDetail::Summary => response["change_counts"] = diff.counts(),
            }
            let preflight = publication
                .policy_sha256
                .filter(|_| publication.dry_run || publication.expected_preflight_sha256.is_some())
                .map(|policy| {
                    let digest = release.probe.as_ref().map_or_else(
                        || binary.sha256(),
                        |probe| Ok(probe.artifact_sha256.clone()),
                    )?;
                    kernel.fingerprint_release(&release, policy, digest)
                })
                .transpose()?;
            if let Some(expected) = publication.expected_preflight_sha256
                && preflight
                    .as_ref()
                    .is_none_or(|actual| actual.sha256 != expected)
            {
                return Err(failure(
                    "release_preflight_changed",
                    None,
                    "the program, release policy, or artifact changed; preflight the current candidate again",
                ));
            }
            check(kernel, &mut response)?;
            let (commit, probe) = kernel.finish_release(release, publication.dry_run)?;
            (
                commit,
                Some((publication, binary, library_evidence, probe, preflight)),
            )
        } else {
            let observations = if restores_fields || (checks.verify && !verified_edit) {
                Some(verify_edits(
                    kernel,
                    &checks,
                    &mut response,
                    args.retargeted.as_ref(),
                )?)
            } else {
                None
            };
            let verified_proofs = if checks.verify || verified_edit {
                kernel.verify_draft_proofs(checks.reuse && !verified_edit)?
            } else {
                proofs::Verified::default()
            };
            check(kernel, &mut response)?;
            let mut commit = kernel.commit(checks.policy.as_ref(), checks.migration.as_ref())?;
            commit.proofs = verified_proofs;
            if let Some(observations) = observations {
                kernel.remember_verification(observations);
            }
            (commit, None)
        };
        let dry_run = publication.as_ref().is_some_and(|release| release.dry_run);
        if dry_run {
            response["revision"] = json!(args.revision);
            response["candidate_revision"] = json!(commit.revision);
        } else {
            response["revision"] = json!(commit.revision);
        }
        if let Some(count) = commit.checked_calls {
            response["checked_calls"] = json!(count);
        }
        if let Some(receipt) = commit.verified_migration {
            response["verified_migration"] = json!(receipt);
        }
        if let Some(receipt) = commit.preservation {
            response["preservation"] = receipt;
        }
        if let Some(receipt) = commit.planned_requirements {
            response["planned_requirements"] = receipt;
        }
        if !commit.native_headers.is_empty() {
            response["native_headers"] = json!(commit.native_headers);
        }
        if !commit.history_independent.is_empty() {
            response["history_independent"] = json!(commit.history_independent);
        }
        if !commit.proofs.verified_result_equivalence.is_empty() {
            response["verified_result_equivalence"] =
                json!(commit.proofs.verified_result_equivalence);
        }
        if !commit.proofs.verified_postconditions.is_empty() {
            response["verified_postconditions"] = json!(commit.proofs.verified_postconditions);
        }
        if checks.reuse {
            add_proof_reuse_counts(
                &mut response,
                commit.proofs.reused_result_equivalence,
                commit.proofs.reused_postconditions,
            );
        }
        if let Some((publication, binary, library_evidence, probe, preflight)) = binary {
            let path = publication.path;
            if let Some(cap) = publication.max_fold_buffer_bytes {
                response["max_fold_buffer_bytes"] = json!(cap);
            }
            if let Some(lookup) = binary.fold_lookup_receipt() {
                response["fold_lookup"] = json!(lookup);
            }
            if let Some(parallel) = binary.fold_parallel_receipt() {
                response["fold_parallel"] = json!(parallel);
            }
            if let Some(digest) = publication.policy_sha256 {
                response["release_policy_sha256"] = json!(digest);
            }
            // After the commit a publication race must leave the graph and existing file intact.
            let publication_result = if publication.dry_run {
                Ok(())
            } else {
                let digest = preflight
                    .as_ref()
                    .map(|outcome| outcome.artifact_sha256.as_str())
                    .or_else(|| {
                        probe
                            .as_ref()
                            .map(|outcome| outcome.artifact_sha256.as_str())
                    });
                binary.publish(path, digest)
            };
            response["artifact"] = match publication_result {
                Ok(()) => {
                    if let Some(evidence) = library_evidence {
                        response["baseline_evidence"] = json!(evidence);
                    }
                    if let Some(probe) = probe {
                        response["native_probe"] = json!(probe);
                    }
                    let status = if publication.dry_run {
                        "verified"
                    } else {
                        "published"
                    };
                    let mut artifact = json!({"status":status,"output":path});
                    if let Some(preflight) = preflight {
                        response["preflight_sha256"] = json!(preflight.sha256);
                        artifact["sha256"] = json!(preflight.artifact_sha256);
                    }
                    artifact
                }
                Err(diagnostics) => {
                    json!({"status":"failed","output":path,"diagnostics":diagnostics})
                }
            };
        }
        if matches!(args.receipt, ResponseDetail::Summary) {
            for (requirements, count) in [
                ("verified_requirements", "verified_requirements_count"),
                (
                    "verified_result_equivalence",
                    "verified_result_equivalence_count",
                ),
                ("verified_postconditions", "verified_postconditions_count"),
            ] {
                if let Some(confirmed) = response.as_object_mut().unwrap().remove(requirements) {
                    response[count] = json!(
                        confirmed
                            .as_array()
                            .expect("verified requirements are IDs")
                            .len()
                    );
                }
            }
        }
        Ok(response)
    })();
    if let Err(diagnostics) = &mut result {
        if mode == DraftMode::Atomic {
            kernel.rollback().expect("failed apply retains its draft");
        } else if let Some(first) = diagnostics.first_mut() {
            let draft = kernel.draft().expect("failed apply retains its draft");
            first.draft = Some(DraftReceipt {
                revision: args.revision,
                next_id: draft.next_id,
                applied_edits: applied,
            });
        }
        if matches!(args.diagnostics, ResponseDetail::Summary) {
            summarize_native_failures(diagnostics);
        }
    }
    result
}

struct StagedRelease {
    release: VerifiedRelease,
    binary: native::VerifiedArtifact,
    library_evidence: Option<crate::review::evidence::Evidence>,
    verified_requirements: Vec<Id>,
}

fn stage_release(
    kernel: &Kernel,
    checks: &EditChecks,
    publication: &Publication<'_>,
    advance: bool,
) -> Outcome<StagedRelease> {
    let prepared = kernel.prepare_release(
        checks.policy.as_ref(),
        checks.migration.as_ref(),
        ReleaseChecks {
            native_headers: publication.native_headers,
            native_probe: publication.native_probe,
            baseline: publication.preserve_from,
            baseline_evidence: publication.baseline_evidence,
            allow_toolchain_change: publication.allow_toolchain_change,
            plan: publication.plan_from,
            revise_requirements: publication.revise_requirements,
            revise_requirements_for: publication.revise_requirements_for,
        },
        advance,
    )?;
    let (verified, binary) = native::verified_artifact(
        kernel.draft()?,
        publication.path,
        publication.artifact,
        publication.export_library_evidence,
        publication.max_fold_buffer_bytes,
        publication.fold_options,
    )?;
    let library_evidence = publication
        .export_library_evidence
        .then(|| kernel.release_library_evidence(&prepared, &binary))
        .transpose()?;
    let release = kernel.verify_release(
        prepared,
        &binary,
        &verified,
        publication.native_probe,
        publication.history_independent,
    )?;
    Ok(StagedRelease {
        release,
        binary,
        library_evidence,
        verified_requirements: verified.native,
    })
}

fn output_path(kernel: &Kernel, output: &str) -> Outcome<PathBuf> {
    let safe = |byte: u8| byte.is_ascii_alphanumeric() || b"_-".contains(&byte);
    let mut bytes = output.bytes();
    if !bytes.next().is_some_and(safe)
        || !bytes.all(|byte| safe(byte) || byte == b'.')
        || output.to_ascii_lowercase().ends_with(".spg.json")
    {
        return Err(failure(
            "invalid_output",
            None,
            "use a new executable filename in the project directory",
        ));
    }
    Ok(kernel.directory().join(output))
}

fn is_direct_acceptance_example(edit: &Request, target: Id) -> bool {
    match edit {
        Request::DeriveExample(spec) => spec.retained_direct_for(target),
        Request::Insert {
            node:
                Node::Requirement {
                    targets,
                    retained: true,
                    expected_result: Some(_),
                    substitute: None,
                    ..
                },
        } => targets.as_slice() == [target],
        _ => false,
    }
}

fn verify_edits(
    kernel: &mut Kernel,
    checks: &EditChecks,
    response: &mut Value,
    retargeted: Option<&native::RetargetedCExamples>,
) -> Outcome<native::Observations> {
    let mut report = kernel.verify_graph(kernel.draft()?, checks.reuse, retargeted)?;
    let mut passed = report.passed_requirements_with_proofs(proofs::has_checks(kernel.draft()?));
    if let Err(diagnostics) = &mut passed
        && checks.repair_from_base
    {
        let base = kernel.committed();
        let (repair, _) =
            native::snapshot_repair::propose_from_base(kernel.draft()?, base, &report).map_err(
                |details| {
                    let mut combined = std::mem::take(diagnostics);
                    combined.extend(details);
                    combined
                },
            )?;
        let restorations: Vec<_> = repair
            .nodes()
            .iter()
            .map(|&id| (id, base.nodes[&id].clone()))
            .collect();
        drop(report);
        for (id, restored) in restorations {
            kernel.replace(id, restored)?;
        }
        report = kernel.verify_graph(kernel.draft()?, checks.reuse, retargeted)?;
        passed = report.passed_requirements();
        response["snapshot_repair"] = json!(repair);
    }
    response["verified_requirements"] = json!(passed?);
    if retargeted.is_some() {
        response["verified_alias_examples_count"] = json!(report.retargeted_check_count());
    }
    if !report.pending_file_effects.is_empty() {
        response["pending_file_effects"] = json!(report.pending_file_effects);
    }
    if !report.pending_delegations.is_empty() {
        response["pending_delegations"] = json!(report.pending_delegations);
    }
    if checks.reuse {
        report.add_reuse_counts(response);
    }
    Ok(report.into_observations())
}

fn build(args: Build, kernel: &Kernel) -> Outcome<Value> {
    let destination = output_path(kernel, &args.output)?;
    let graph = kernel.committed();
    native::compile(graph, &destination, args.artifact)?;
    Ok(json!({"revision":graph.revision,"output":destination}))
}
