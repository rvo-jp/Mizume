use super::{
    IncomingKind, MAX_EDITS, MAX_NAMES, MAX_NODES, MAX_SUBTREE_PAGE, MAX_SUBTREES, api_usage,
    release_selection::MAX_RELEASE_CANDIDATES,
};
use crate::{
    call_policy::MAX_EXCEPTIONS,
    check::MAX_DEPTH,
    model::{BYTE_LIMIT, NativeTarget},
    native,
    review::plan::MAX_REQUIREMENT_REVISIONS,
};
use serde_json::{Value, json};
use std::ffi::OsStr;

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
