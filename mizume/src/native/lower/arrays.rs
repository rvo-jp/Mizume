//! Resolve local array extents and keep capacity and addresses private to lowering.
use super::{Function, llvm_type};
use crate::model::{ArrayRepeat, Graph, Id, Node, Type};
use std::{borrow::Cow, fmt::Write};

pub(super) const VIEW_TYPE: &str = "{ ptr, i32 }";

#[derive(Default)]
pub(super) struct ArrayStorage {
    live: usize,
    allocated: usize,
}

impl ArrayStorage {
    pub(super) fn scope(&self) -> usize {
        self.live
    }

    pub(super) fn leave_scope(&mut self, inherited: usize) {
        self.live = inherited;
    }

    pub(super) fn has_heap_slots(&self) -> bool {
        self.allocated != 0
    }

    fn next_slot(&mut self) -> (usize, bool) {
        let slot = self.live;
        self.live += 1;
        let new_slot = slot == self.allocated;
        if new_slot {
            self.allocated += 1;
        }
        (slot, new_slot)
    }
}

struct Layout {
    element: Cow<'static, str>,
    capacity: usize,
    inline: bool,
    dynamic: bool,
}

impl Layout {
    fn of(graph: &Graph, id: Id) -> Self {
        let Node::Array {
            ty,
            elements,
            repeat,
            inline,
            ..
        } = &graph.nodes[&id]
        else {
            unreachable!("array bindings were validated");
        };
        Self {
            element: llvm_type(*ty),
            capacity: repeat.map_or(elements.len(), |repeat| repeat.capacity() as usize),
            inline: *inline,
            dynamic: matches!(repeat, Some(ArrayRepeat::Bounded { .. })),
        }
    }

    fn length(&self, id: Id) -> String {
        if self.dynamic {
            format!("%length_{id}")
        } else {
            self.capacity.to_string()
        }
    }
}

impl Function<'_> {
    pub(super) fn declare_array(&mut self, id: Id) {
        let Node::Array {
            elements, repeat, ..
        } = &self.graph.nodes[&id]
        else {
            unreachable!("array declarations were validated");
        };
        let layout = Layout::of(self.graph, id);
        if let Some(ArrayRepeat::Bounded { length, max }) = *repeat {
            let requested = self.expression(length);
            self.checks_bounds = true;
            writeln!(
                self.body,
                r#"  %length_{id} = add i32 {requested}, 0
  %length_fits_{id} = icmp ule i32 %length_{id}, {max}
  br i1 %length_fits_{id}, label %sized_{id}, label %bounds_failure
sized_{id}:"#
            )
            .unwrap();
        }
        let ty = &layout.element;
        if layout.inline {
            let capacity = layout.capacity.max(1);
            writeln!(self.allocas, "  %data_{id} = alloca [{capacity} x {ty}]").unwrap();
        } else {
            self.reserve_array(id, &layout);
        }

        if repeat.is_some() {
            let value = self.expression(elements[0]);
            let length = layout.length(id);
            writeln!(
                self.body,
                r#"  br label %fill_start_{id}
fill_start_{id}:
  %has_elements_{id} = icmp ne i32 {length}, 0
  br i1 %has_elements_{id}, label %fill_{id}, label %fill_done_{id}
fill_{id}:
  %at_{id} = phi i32 [ 0, %fill_start_{id} ], [ %next_{id}, %fill_{id} ]
  %cell_{id} = getelementptr inbounds {ty}, ptr %data_{id}, i32 %at_{id}
  store {ty} {value}, ptr %cell_{id}
  %next_{id} = add nuw nsw i32 %at_{id}, 1
  %filled_{id} = icmp eq i32 %next_{id}, {length}
  br i1 %filled_{id}, label %fill_done_{id}, label %fill_{id}
fill_done_{id}:"#
            )
            .unwrap();
            return;
        }
        for (index, &element) in elements.iter().enumerate() {
            let value = self.expression(element);
            writeln!(
                self.body,
                "  %init_{id}_{index} = getelementptr inbounds {ty}, ptr %data_{id}, i64 {index}\n  store {ty} {value}, ptr %init_{id}_{index}"
            ).unwrap();
        }
    }

    fn reserve_array(&mut self, id: Id, layout: &Layout) {
        // Checked scopes keep each address live through its last possible use.
        // Sibling blocks can reuse the same per-call slot.
        let (slot, new_slot) = self.arrays.next_slot();
        if new_slot {
            writeln!(
                self.allocas,
                r#"  %array_slot_{slot} = alloca ptr
  %array_capacity_{slot} = alloca i64
  store ptr null, ptr %array_slot_{slot}
  store i64 0, ptr %array_capacity_{slot}"#
            )
            .unwrap();
        }
        let ty = &layout.element;
        let length = if layout.dynamic {
            layout.length(id)
        } else {
            layout.capacity.max(1).to_string()
        };
        writeln!(
            self.body,
            r#"  %extent_{id} = getelementptr {ty}, ptr null, i32 {length}
  %layout_bytes_{id} = ptrtoint ptr %extent_{id} to i64
  %needs_address_{id} = icmp ne i32 {length}, 0
  %minimum_bytes_{id} = zext i1 %needs_address_{id} to i64
  %zero_bytes_{id} = icmp eq i64 %layout_bytes_{id}, 0
  %bytes_{id} = select i1 %zero_bytes_{id}, i64 %minimum_bytes_{id}, i64 %layout_bytes_{id}
  %capacity_{id} = load i64, ptr %array_capacity_{slot}
  %need_array_{id} = icmp ugt i64 %bytes_{id}, %capacity_{id}
  br i1 %need_array_{id}, label %allocate_{id}, label %initialize_{id}
allocate_{id}:
  %old_array_{id} = load ptr, ptr %array_slot_{slot}
  call void @free(ptr %old_array_{id})
  store ptr null, ptr %array_slot_{slot}
  %allocation_{id} = call ptr @malloc(i64 %bytes_{id})
  %allocated_{id} = icmp ne ptr %allocation_{id}, null
  br i1 %allocated_{id}, label %remember_{id}, label %allocation_failure
remember_{id}:
  store ptr %allocation_{id}, ptr %array_slot_{slot}
  store i64 %bytes_{id}, ptr %array_capacity_{slot}
  br label %initialize_{id}
initialize_{id}:
  %data_{id} = load ptr, ptr %array_slot_{slot}"#
        )
        .unwrap();
    }

    pub(super) fn release_array_storage(&mut self) {
        for slot in 0..self.arrays.allocated {
            writeln!(
                self.body,
                "  %release_array_{slot} = load ptr, ptr %array_slot_{slot}\n  call void @free(ptr %release_array_{slot})"
            ).unwrap();
        }
    }

    pub(super) fn array_length(&mut self, array: Id, at: Id) -> String {
        if matches!(
            self.graph.nodes[&array],
            Node::Parameter {
                ty: Type::ArrayView(_),
                ..
            }
        ) {
            writeln!(
                self.body,
                "  %length_{at} = extractvalue {VIEW_TYPE} %param_{array}, 1"
            )
            .unwrap();
            format!("%length_{at}")
        } else {
            Layout::of(self.graph, array).length(array)
        }
    }

    pub(super) fn array_borrow(&mut self, id: Id, array: Id) {
        let length = self.array_length(array, id);
        writeln!(
            self.body,
            "  %array_view_{id} = insertvalue {VIEW_TYPE} poison, ptr %data_{array}, 0\n  %v_{id} = insertvalue {VIEW_TYPE} %array_view_{id}, i32 {length}, 1"
        ).unwrap();
    }

    pub(super) fn checked_element(
        &mut self,
        id: Id,
        array: Id,
        index: Id,
        absent: Option<&str>,
    ) -> Cow<'static, str> {
        let length = self.array_length(array, id);
        let index = self.expression(index);
        self.checks_bounds |= absent.is_none();
        let absent = absent.unwrap_or("bounds_failure");
        writeln!(
            self.body,
            r#"  %in_bounds_{id} = icmp ult i32 {index}, {length}
  br i1 %in_bounds_{id}, label %index_{id}, label %{absent}
index_{id}:"#
        )
        .unwrap();
        let (ty, pointer) = match self.graph.nodes[&array] {
            Node::Parameter {
                ty: Type::ArrayView(view),
                ..
            } => {
                let element = self
                    .graph
                    .array_view_element(view)
                    .expect("checked array view");
                let pointer = format!("%view_data_{id}");
                writeln!(
                    self.body,
                    "  {pointer} = extractvalue {VIEW_TYPE} %param_{array}, 0"
                )
                .unwrap();
                (llvm_type(element), pointer)
            }
            Node::Array { ty, .. } => (llvm_type(ty), format!("%data_{array}")),
            _ => unreachable!("validated array access"),
        };
        writeln!(
            self.body,
            "  %element_{id} = getelementptr inbounds {ty}, ptr {pointer}, i32 {index}"
        )
        .unwrap();
        ty
    }
}
