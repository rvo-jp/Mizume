use crate::model::Node;

/// Project exact declaration field changes without copying fixture contents.
pub(super) fn changed(before: &Node, after: &Node) -> Vec<&'static str> {
    let mut changed = Vec::new();

    macro_rules! compare {
        ($kind:ident { $($field:ident => $other:ident),+ $(,)? }) => {
            if let (Node::$kind { $($field),+ }, Node::$kind { $($field: $other),+ }) = (before, after) {
                $(if $field != $other {
                    changed.push(stringify!($field));
                })+
            }
        };
    }
    compare!(Requirement {
        retained => new_retained,
        preserve_reference => new_reference,
        preserve_result_from => new_result_commit,
        postcondition => new_postcondition,
        delegation => new_delegation,
        allowed_file_effects => new_effects,
        file_read_limits => new_limits,
        publish_output_on_success => new_output_commit,
        forbid_calls => new_call_scope,
        parameter_flow => new_parameter_flow,
        statement => new_statement,
        targets => new_targets,
        expected_result => new_result,
        substitute => new_substitute,
        exit_code => new_exit,
        inputs => new_inputs,
        files => new_files,
        streams => new_streams,
        argv => new_argv,
        arguments => new_arguments,
    });
    compare!(CExport {
        symbol => new_symbol,
        function => new_function,
        arity => new_arity,
        signature => new_signature,
        result => new_result,
        layout => new_layout,
    });
    changed
}
