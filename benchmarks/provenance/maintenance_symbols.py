"""Find syntactic function scopes for the two pinned native maintenance cohorts."""
from dataclasses import dataclass
from functools import lru_cache
from tree_sitter import Language, Parser
import tree_sitter_cpp
import tree_sitter_rust


@dataclass(frozen=True, order=True)
class Function:
    start: int
    end: int
    name: str


def name_of(node):
    if node.type == "function_item":
        return node.child_by_field_name("name")
    decl = node.child_by_field_name("declarator")
    while decl is not None:
        if decl.type in ("identifier", "field_identifier", "operator_name", "destructor_name"):
            return decl
        if decl.type == "qualified_identifier":
            decl = decl.child_by_field_name("name")
        else:
            decl = decl.child_by_field_name("declarator")
    return None


@lru_cache(maxsize=128)
def functions(text, rust):
    parser = Parser(Language((tree_sitter_rust if rust else tree_sitter_cpp).language()))
    tree = parser.parse(text.encode())
    result = []
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        if node.type in ("function_item", "function_definition"):
            name = name_of(node)
            if name is not None:
                last_line = node.end_point.row - (node.end_point.column == 0)
                result.append(Function(node.start_point.row, last_line, name.text.decode()))
        pending.extend(reversed(node.named_children))
    return tuple(sorted(result))


def containing(scopes, indices):
    return {scope for scope in scopes if any(scope.start <= i <= scope.end for i in indices)}
