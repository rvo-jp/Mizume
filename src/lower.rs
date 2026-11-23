use crate::{
    check::Buildable,
    entry,
    model::{Graph, Id, Node, Operator, Type},
};
use std::fmt::Write;

pub fn llvm(program: &Buildable<'_>) -> String {
    let graph = program.graph();
    let mut module = String::new();
    entry::emit(&mut module, program);
    let mut uses_arrays = false;
    for (&id, node) in &graph.nodes {
        if let Node::Function {
            params,
            body,
            returns,
            result,
            ..
        } = node
        {
            let mut function = Function {
                graph,
                allocas: String::new(),
                body: String::new(),
                arrays: Vec::new(),
                checks_bounds: false,
            };
            function.block(*body);
            let result = function.expression(*result);
            function.finish(*returns, &result);
            uses_arrays |= !function.arrays.is_empty();
            write!(module, "define internal {} @fn_{id}(", llvm_type(*returns)).unwrap();
            for (index, param) in params.iter().enumerate() {
                if index > 0 {
                    module.push_str(", ");
                }
                let Node::Parameter { ty, .. } = graph.nodes[param] else {
                    unreachable!("parameters were validated")
                };
                write!(module, "{} %param_{param}", llvm_type(ty)).unwrap();
            }
            writeln!(
                module,
                ") {{\nentry:\n{}{}}}\n",
                function.allocas, function.body,
            )
            .unwrap();
        }
    }
    if uses_arrays {
        module.push_str(
            "declare ptr @malloc(i64)\ndeclare void @free(ptr)\ndeclare void @_Exit(i32) noreturn\n",
        );
    }
    module
}

pub(crate) fn llvm_type(ty: Type) -> &'static str {
    match ty {
        Type::I32 => "i32",
        Type::Bool => "i1",
    }
}

struct Function<'a> {
    graph: &'a Graph,
    allocas: String,
    body: String,
    arrays: Vec<Id>,
    checks_bounds: bool,
}

impl Function<'_> {
    fn block(&mut self, id: Id) {
        let Node::Block { statements } = &self.graph.nodes[&id] else {
            unreachable!("containment was validated")
        };
        for &id in statements {
            match self.graph.nodes[&id] {
                Node::Let { ty, value, .. } => {
                    // Allocate once per call, even if the declaration is inside a loop.
                    writeln!(self.allocas, "  %slot_{id} = alloca {}", llvm_type(ty)).unwrap();
                    self.store(id, value, ty);
                }
                Node::Set { binding, value } => {
                    let Node::Let { ty, .. } = self.graph.nodes[&binding] else {
                        unreachable!("assignment targets were validated")
                    };
                    self.store(binding, value, ty);
                }
                Node::Array {
                    ty, ref elements, ..
                } => self.declare_array(id, ty, elements),
                Node::StoreElement {
                    array,
                    index,
                    value,
                } => {
                    let ty = self.checked_element(id, array, index);
                    let value = self.expression(value);
                    writeln!(self.body, "  store {ty} {value}, ptr %element_{id}").unwrap();
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    let condition = self.expression(condition);
                    writeln!(
                        self.body,
                        "  br i1 {condition}, label %then_{id}, label %else_{id}\nthen_{id}:"
                    )
                    .unwrap();
                    self.block(then_block);
                    writeln!(self.body, "  br label %join_{id}\nelse_{id}:").unwrap();
                    self.block(else_block);
                    writeln!(self.body, "  br label %join_{id}\njoin_{id}:").unwrap();
                }
                Node::While { condition, body } => {
                    writeln!(self.body, "  br label %test_{id}\ntest_{id}:").unwrap();
                    let condition = self.expression(condition);
                    writeln!(
                        self.body,
                        "  br i1 {condition}, label %loop_{id}, label %end_{id}\nloop_{id}:"
                    )
                    .unwrap();
                    self.block(body);
                    writeln!(self.body, "  br label %test_{id}\nend_{id}:").unwrap();
                }
                _ => unreachable!("containment was validated"),
            }
        }
    }

    fn array_layout(&self, id: Id) -> (&'static str, usize) {
        let Node::Array { ty, elements, .. } = &self.graph.nodes[&id] else {
            unreachable!("array bindings were validated")
        };
        (llvm_type(*ty), elements.len())
    }

    fn declare_array(&mut self, id: Id, ty: Type, elements: &[Id]) {
        let ty = llvm_type(ty);
        let length = elements.len();
        let allocation = length.max(1);
        self.arrays.push(id);
        // The slot belongs to this function activation. A declaration reached
        // again in a loop resets its values and reuses the same allocation.
        writeln!(
            self.allocas,
            "  %array_{id} = alloca ptr\n  store ptr null, ptr %array_{id}"
        )
        .unwrap();
        writeln!(
            self.body,
            r#"  %old_array_{id} = load ptr, ptr %array_{id}
  %need_array_{id} = icmp eq ptr %old_array_{id}, null
  br i1 %need_array_{id}, label %allocate_{id}, label %initialize_{id}
allocate_{id}:
  %extent_{id} = getelementptr [{allocation} x {ty}], ptr null, i64 1
  %bytes_{id} = ptrtoint ptr %extent_{id} to i64
  %allocation_{id} = call ptr @malloc(i64 %bytes_{id})
  %allocated_{id} = icmp ne ptr %allocation_{id}, null
  br i1 %allocated_{id}, label %remember_{id}, label %allocation_failure
remember_{id}:
  store ptr %allocation_{id}, ptr %array_{id}
  br label %initialize_{id}
initialize_{id}:
  %data_{id} = load ptr, ptr %array_{id}"#
        )
        .unwrap();
        for (index, &element) in elements.iter().enumerate() {
            let value = self.expression(element);
            writeln!(
                self.body,
                "  %init_{id}_{index} = getelementptr inbounds [{length} x {ty}], ptr %data_{id}, i64 0, i64 {index}\n  store {ty} {value}, ptr %init_{id}_{index}"
            )
            .unwrap();
        }
    }

    fn checked_element(&mut self, id: Id, array: Id, index: Id) -> &'static str {
        let (ty, length) = self.array_layout(array);
        let index = self.expression(index);
        self.checks_bounds = true;
        writeln!(
            self.body,
            r#"  %in_bounds_{id} = icmp ult i32 {index}, {length}
  br i1 %in_bounds_{id}, label %index_{id}, label %bounds_failure
index_{id}:
  %base_{id} = load ptr, ptr %array_{array}
  %offset_{id} = zext i32 {index} to i64
  %element_{id} = getelementptr inbounds [{length} x {ty}], ptr %base_{id}, i64 0, i64 %offset_{id}"#
        )
        .unwrap();
        ty
    }

    fn finish(&mut self, returns: Type, result: &str) {
        for array in &self.arrays {
            writeln!(
                self.body,
                "  %release_{array} = load ptr, ptr %array_{array}\n  call void @free(ptr %release_{array})"
            )
            .unwrap();
        }
        writeln!(self.body, "  ret {} {result}", llvm_type(returns)).unwrap();
        if !self.arrays.is_empty() {
            self.body
                .push_str("allocation_failure:\n  call void @_Exit(i32 66)\n  unreachable\n");
        }
        if self.checks_bounds {
            self.body
                .push_str("bounds_failure:\n  call void @_Exit(i32 65)\n  unreachable\n");
        }
    }

    fn store(&mut self, binding: Id, value: Id, ty: Type) {
        let value = self.expression(value);
        writeln!(
            self.body,
            "  store {} {value}, ptr %slot_{binding}",
            llvm_type(ty)
        )
        .unwrap();
    }

    fn expression(&mut self, id: Id) -> String {
        match &self.graph.nodes[&id] {
            Node::I32 { value } => return value.to_string(),
            Node::Bool { value } => return value.to_string(),
            Node::Read { binding } => match self.graph.nodes[binding] {
                Node::Parameter { .. } => return format!("%param_{binding}"),
                Node::Let { ty, .. } => {
                    writeln!(
                        self.body,
                        "  %v_{id} = load {}, ptr %slot_{binding}",
                        llvm_type(ty)
                    )
                    .unwrap();
                }
                _ => unreachable!("bindings were validated"),
            },
            Node::LoadElement { array, index } => {
                let ty = self.checked_element(id, *array, *index);
                writeln!(self.body, "  %v_{id} = load {ty}, ptr %element_{id}").unwrap();
            }
            Node::ArrayLen { array } => return self.array_layout(*array).1.to_string(),
            Node::Binary { op, left, right } => {
                let left = self.expression(*left);
                let right = self.expression(*right);
                let instruction = match op {
                    Operator::Add => "add",
                    Operator::Subtract => "sub",
                    Operator::Multiply => "mul",
                    Operator::LessThan => "icmp slt",
                    Operator::Equal => "icmp eq",
                };
                writeln!(self.body, "  %v_{id} = {instruction} i32 {left}, {right}").unwrap();
            }
            Node::Call { function, args } => {
                let Node::Function {
                    params, returns, ..
                } = &self.graph.nodes[function]
                else {
                    unreachable!("calls were validated")
                };
                let mut operands = String::new();
                for (&arg, &param) in args.iter().zip(params) {
                    let Node::Parameter { ty, .. } = self.graph.nodes[&param] else {
                        unreachable!("parameters were validated")
                    };
                    if !operands.is_empty() {
                        operands.push_str(", ");
                    }
                    let value = self.expression(arg);
                    write!(operands, "{} {value}", llvm_type(ty)).unwrap();
                }
                writeln!(
                    self.body,
                    "  %v_{id} = call {} @fn_{function}({operands})",
                    llvm_type(*returns)
                )
                .unwrap();
            }
            _ => unreachable!("buildable expressions were validated"),
        }
        format!("%v_{id}")
    }
}

#[cfg(all(test, target_os = "macos", target_arch = "aarch64"))]
mod tests;
