use super::{Function, llvm_type, sums::emit_variant};
use crate::model::{AffineForm, FieldValue, Id, ProjectionOutcome, RecordProjection, Type};
use std::fmt::Write;

impl Function<'_> {
    pub(super) fn project_record(&mut self, id: Id, projection: Id, source: Id) {
        let plan = RecordProjection::resolve(self.graph, projection).expect("checked projection");
        let source = self.expression(source);
        self.projection_rows(id, &plan, &source);
        let view = Type::Record(plan.view);
        self.insert_field(
            view,
            "zeroinitializer",
            plan.rows[0].field,
            &format!("%projection_{id}_row_0"),
            &format!("%projection_{id}_view"),
        );
        self.insert_field(
            view,
            &format!("%projection_{id}_view"),
            plan.rows[1].field,
            &format!("%projection_{id}_row_1"),
            &format!("%v_{id}"),
        );
    }

    fn projection_rows(&mut self, id: Id, plan: &RecordProjection, source: &str) {
        let [x, y] =
            self.affine_record_inputs(&format!("projection_{id}"), plan.source, source, plan.axes);
        for (index, row) in plan.rows.iter().enumerate() {
            self.affine_i64(
                &format!("projection_{id}_row_{index}"),
                row.form(),
                [&x, &y],
            );
        }
    }

    pub(super) fn affine_record_inputs(
        &mut self,
        name: &str,
        record: Id,
        source: &str,
        axes: [usize; 2],
    ) -> [String; 2] {
        let ty = llvm_type(Type::Record(record));
        std::array::from_fn(|index| {
            let axis = axes[index];
            let value = format!("%{name}_axis_{index}");
            writeln!(self.body,"  %{name}_raw_{index} = extractvalue {ty} {source}, {axis}\n  {value} = sext i32 %{name}_raw_{index} to i64").unwrap();
            value
        })
    }

    pub(super) fn affine_i64(&mut self, name: &str, form: AffineForm, [left, right]: [&str; 2]) {
        // AffineForm checks the intervals of these intermediate values in order.
        let [a, b] = form.factors;
        let offset = form.offset;
        writeln!(
            self.body,
            r#"  %{name}_left = mul i64 {left}, {a}
  %{name}_right = mul i64 {right}, {b}
  %{name}_linear = add i64 %{name}_left, %{name}_right
  %{name} = add i64 %{name}_linear, {offset}"#
        )
        .unwrap();
    }

    pub(super) fn amend_record_projection(
        &mut self,
        id: Id,
        projection: Id,
        source: Id,
        fields: &[FieldValue],
        outcome: ProjectionOutcome,
    ) {
        let plan = RecordProjection::resolve(self.graph, projection).expect("checked projection");
        let source = self.expression(source);
        let mut requested: [String; 2] =
            std::array::from_fn(|index| format!("%projection_{id}_row_{index}"));
        for FieldValue { field, value } in fields {
            let slot = plan.row_index(*field).expect("checked view field");
            requested[slot] = self.expression(*value);
        }
        if fields.len() == 1 {
            self.projection_rows(id, &plan, &source);
        }
        for (index, (value, (low, high))) in requested.iter().zip(plan.bounds).enumerate() {
            writeln!(self.body, r#"  %projection_{id}_request_low_{index} = icmp sge i64 {value}, {low}
  %projection_{id}_request_high_{index} = icmp sle i64 {value}, {high}
  %projection_{id}_request_ok_{index} = and i1 %projection_{id}_request_low_{index}, %projection_{id}_request_high_{index}"#).unwrap();
        }
        let [first, second] = requested;
        let [first_offset, second_offset] = plan.rows.map(|row| row.offset);
        let determinant = plan.determinant;
        // Row bounds dominate the products and exact division checked by the
        // semantic plan. Missing observations were computed from the old source.
        writeln!(self.body, r#"  %projection_{id}_request_ok = and i1 %projection_{id}_request_ok_0, %projection_{id}_request_ok_1
  br i1 %projection_{id}_request_ok, label %projection_{id}_solve, label %projection_{id}_refused
projection_{id}_solve:
  %projection_{id}_delta_0 = sub i64 {first}, {first_offset}
  %projection_{id}_delta_1 = sub i64 {second}, {second_offset}"#).unwrap();
        let low = i32::MIN;
        let high = i32::MAX;
        for (axis, numerator) in ['x', 'y'].into_iter().zip(plan.inverse_numerators) {
            self.affine_i64(
                &format!("projection_{id}_n{axis}"),
                numerator,
                [
                    &format!("%projection_{id}_delta_0"),
                    &format!("%projection_{id}_delta_1"),
                ],
            );
            writeln!(self.body, r#"  %projection_{id}_value_{axis} = sdiv i64 %projection_{id}_n{axis}, {determinant}
  %projection_{id}_remain_{axis} = srem i64 %projection_{id}_n{axis}, {determinant}
  %projection_{id}_exact_{axis} = icmp eq i64 %projection_{id}_remain_{axis}, 0
  %projection_{id}_low_{axis} = icmp sge i64 %projection_{id}_value_{axis}, {low}
  %projection_{id}_high_{axis} = icmp sle i64 %projection_{id}_value_{axis}, {high}
  %projection_{id}_fits_{axis} = and i1 %projection_{id}_low_{axis}, %projection_{id}_high_{axis}
  %projection_{id}_ok_{axis} = and i1 %projection_{id}_exact_{axis}, %projection_{id}_fits_{axis}"#).unwrap();
        }
        let ty = llvm_type(Type::Record(plan.source));
        let [x, y] = plan.axes;
        writeln!(self.body, r#"  %projection_{id}_ok = and i1 %projection_{id}_ok_x, %projection_{id}_ok_y
  br i1 %projection_{id}_ok, label %projection_{id}_updated, label %projection_{id}_refused
projection_{id}_updated:
  %projection_{id}_next_x = trunc i64 %projection_{id}_value_x to i32
  %projection_{id}_next_y = trunc i64 %projection_{id}_value_y to i32
  %projection_{id}_first = insertvalue {ty} {source}, i32 %projection_{id}_next_x, {x}
  %projection_{id}_next = insertvalue {ty} %projection_{id}_first, i32 %projection_{id}_next_y, {y}"#).unwrap();
        emit_variant(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.updated,
            Some(&format!("%projection_{id}_next")),
            &format!("%projection_{id}_success"),
        );
        writeln!(
            self.body,
            "  br label %projection_{id}_done\nprojection_{id}_refused:"
        )
        .unwrap();
        emit_variant(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.unrepresentable,
            None,
            &format!("%projection_{id}_failure"),
        );
        let ty = llvm_type(Type::Sum(outcome.sum));
        writeln!(self.body, r#"  br label %projection_{id}_done
projection_{id}_done:
  %v_{id} = phi {ty} [ %projection_{id}_success, %projection_{id}_updated ], [ %projection_{id}_failure, %projection_{id}_refused ]"#).unwrap();
    }
}
