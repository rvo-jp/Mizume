use crate::{
    check::Buildable,
    model::{Graph, Id, Node, Operator, Type},
};
use std::fmt::Write;

pub fn llvm(program: &Buildable<'_>) -> String {
    let graph = program.graph();
    let mut module = String::new();
    writeln!(
        module,
        "define i32 @main() {{\nentry:\n  %exit = call i32 @fn_{}()\n  ret i32 %exit\n}}\n",
        program.entry()
    )
    .unwrap();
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
            };
            function.block(*body);
            let result = function.expression(*result);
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
                ") {{\nentry:\n{}{}  ret {} {result}\n}}\n",
                function.allocas,
                function.body,
                llvm_type(*returns),
            )
            .unwrap();
        }
    }
    module
}

fn llvm_type(ty: Type) -> &'static str {
    match ty {
        Type::I32 => "i32",
        Type::Bool => "i1",
    }
}

struct Function<'a> {
    graph: &'a Graph,
    allocas: String,
    body: String,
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
