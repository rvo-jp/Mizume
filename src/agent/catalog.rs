mod wire;
pub(super) use wire::node_guide;

use super::{
    MAX_EDITS, MAX_NAMES, MAX_NODES, MAX_SUBTREE_PAGE, MAX_SUBTREES, api_usage,
    release_selection::MAX_RELEASE_CANDIDATES,
};
use crate::{
    call_policy::MAX_EXCEPTIONS,
    check::MAX_DEPTH,
    model::{BYTE_LIMIT, EdgeKind},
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
    let sha256_pattern = "^[0-9a-f]{64}$";
    let snapshot_sha256 = json!({
        "type":"string","pattern":sha256_pattern,
        "description":"Optional base fingerprint from overview with include_snapshot_sha256:true. Use with the revision when resuming across sessions."
    });
    let expected_result = wire::reference("ReturnValue");
    let ty = wire::reference("Type");
    let symbol = json!({"type":"string","pattern":crate::library::C_SYMBOL_PATTERN});
    let depth = json!({"type":"integer","minimum":0,"maximum":MAX_DEPTH});
    let literal = wire::reference("Literal");
    let scalar_case = json!({"type":"object","required":["inputs","expected_result"],"additionalProperties":false,
                            "properties":{"inputs":{"type":"array","items":literal},"expected_result":literal}});
    let saved_case = json!({"type":"object","required":["from_requirement"],"additionalProperties":false,
                           "properties":{"from_requirement":id,"expected_result":expected_result}});
    let api_case = json!({
                  "description":"Compare direct saved examples at exact typed inputs, including output buffer initial bytes. A saved case can require return fields and output bytes. With from_requirement, optionally give expected_result of the same type to reuse the input and request another return value. Use all_of for several distinct inputs with the same signature. Each entry matches if every case has a complete agreeing example, differs if any case has a known difference, and is unrecorded when evidence is missing. Conflicting evidence takes precedence. incompatible means the input or result types do not fit. Substitution and path examples are excluded.",
                  "oneOf":[scalar_case,saved_case,{"type":"object","required":["all_of"],"additionalProperties":false,
                        "properties":{"all_of":{"type":"array","minItems":api_usage::MIN_CASES,
                            "maxItems":api_usage::MAX_CASES,"items":{"oneOf":[scalar_case,saved_case]}}}}]});
    let for_call = json!({
        "type":"object","additionalProperties":false,
         "required":["allowed_file_effects"],
        "properties":{
            "parameters":{"type":"array","maxItems":api_usage::MAX_CALL_PARAMETERS,"items":ty},
            "returns":ty,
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
    let reference_example = wire::reference("ReferenceExample");
    let edits = json!({"type":"array","minItems":0,"maxItems":MAX_EDITS,
        "items":{"oneOf":wire::edits()["oneOf"]}});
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
            json!({"after":page_cursor,"module":id_or_name,"view":{"enum":["public_api","public_c_api"]},"include_snapshot_sha256":{"type":"boolean","description":"Return the committed snapshot fingerprint for apply or deliver across sessions."},"case":api_case,"case_decision":{"type":"boolean"},"for_call":for_call,"include_nodes":{"type":"boolean"},"include_node_guide":{"type":"boolean"},"include_file_effects":{"type":"boolean"},"include_file_paths":{"type":"boolean"},"file_effect":{"enum":["read","write"]},"names":{"type":"array","items":{"type":"string"},"maxItems":MAX_NAMES}}),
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
                "file_sizes_only":{"type":"boolean"},"draft":{"type":"boolean"},"incoming_to":id,"incoming_kind":{"enum":schemars::schema_for!(EdgeKind).to_value()["enum"]},"incoming_context":{"type":"boolean"},"after":page_cursor}),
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
            json!({"revision":revision,"snapshot_sha256":snapshot_sha256,"verify":{"type":"boolean"},"reuse":{"type":"boolean"},"diagnostics":diagnostics,"receipt":receipt,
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
            "Verify and publish a tested artifact to a new filename. Send edits to commit a change, or edits:[] to use the committed revision unchanged. Set dry_run:true for a release preflight receipt. With a host release policy, pass its preflight_sha256 as expected_preflight_sha256 and any preflight_allocation_nonce when publishing the same candidate. Executables require an exit-code example; dylib requires a C export example. Set preserve_from to the full Git ID of an approved baseline. baseline_evidence reads approved observations from that commit. Set allow_toolchain_change:true to use a trusted historical record on the same native target and execute the candidate. Use plan_from with an approved requirements commit to require its retained checks. With both commits, revise_requirements selects specific old checks, or revise_requirements_for selects changed checks directly attached to one target in the approved plan. Set max_fold_buffer_bytes on executables to cap each file fold for this release. Set export_library_evidence:true for the published C library SHA-256 and its accepted observations. A release policy configured by the host supplies fixed approvals automatically. With a host-approved observation probe, selection publishes the sole passing candidate. Provide metric to choose the unique best passing candidate with a metrics probe. Top-level edits are shared across candidates. If publication fails after commit, retry with edits:[] and a new name.",
            json!({"revision":revision,"snapshot_sha256":snapshot_sha256,"edits":edits,"output":output,"call_policy":policy,"public_migration":migration,"diagnostics":diagnostics,"receipt":receipt,
                "artifact":{"enum":["executable","dylib"]},"export_library_evidence":{"type":"boolean"},"dry_run":{"type":"boolean"},
                "max_fold_buffer_bytes":{"type":"integer","minimum":1,"maximum":BYTE_LIMIT},
                "fold_lookup_budget_bytes":{"type":"integer","minimum":0,"maximum":u32::MAX},
                "fold_parallel_lanes":{"type":"integer","minimum":1,"maximum":native::fold_parallel::MAX_LANES},
                "expected_preflight_sha256":{"type":"string","pattern":sha256_pattern},
                "retain_preflight":{"type":"boolean","description":"With dry_run, keep one supported native artifact and candidate in this MCP connection."},
                "publish_preflight_sha256":{"type":"string","pattern":sha256_pattern,"description":"Send this field alone to publish the retained preflight from this connection."},
                "preflight_allocation_nonce":{"type":"string","pattern":"^[A-Za-z0-9_-]{21}[AQgw]$"},
                "selection":release_selection_schema,
                "preserve_from":git_commit,"baseline_evidence":{"type":"string"},"allow_toolchain_change":{"type":"boolean"},"plan_from":git_commit,
                "revise_requirements":{"type":"array","items":id,"maxItems":MAX_REQUIREMENT_REVISIONS,"uniqueItems":true},
                "revise_requirements_for":id}),
            &[],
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
                   "case":api_case,"symbol":symbol,"inherit_examples":{"type":"boolean"},
                   "diagnostics":{"enum":["summary","full"],"description":"Native failure details. Defaults to summary with counts and representative failed examples."}}),
            &["module", "case", "symbol"],
            false
        )
    ]);
    for tool in tools.as_array_mut().expect("the catalog is an array") {
        let name = tool["name"].as_str().expect("every tool has a name");
        let is_delivery = name == "deliver";
        if (is_delivery && catalog != Catalog::Full)
            || (name == "apply" && catalog == Catalog::Compact)
        {
            let description = if is_delivery {
                "Commit and publish the tested executable or dylib using apply edits. Set dry_run:true to preflight a candidate. Requires a saved example for the emitted artifact. Use describe with tool:deliver for the complete schema."
            } else {
                "Validate ordered edits against a revision and commit atomically. Use verify:true to run saved examples. Use describe with tool:apply for typed edit fields."
            };
            let item = &mut tool["inputSchema"]["properties"]["edits"]["items"];
            *item =
                json!({"type":"object","required":["op"],"properties":{"op":wire::edit_names()}});
            tool["description"] = json!(description);
        }
        if is_delivery {
            tool["inputSchema"]["oneOf"] = json!([
                {"required":["revision","edits","output"],"not":{"required":["publish_preflight_sha256"]}},
                {"required":["publish_preflight_sha256"],"maxProperties":1}
            ]);
        }
        wire::attach_definitions(&mut tool["inputSchema"]);
    }
    tools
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
    json!({
        "name":name,"description":description,
        "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":false},
        "annotations":{"readOnlyHint":read_only,"openWorldHint":false}
    })
}
