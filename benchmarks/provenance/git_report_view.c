/* Experimental client display adapter. The caller retains ownership of refs
 * and reports. Only the temporary view's inline name needs its own storage. */
static int print_one_push_status(struct ref *ref, const char *dest, int count,
                                 int porcelain, int summary_width)
{
	struct ref_push_report *report;
	int printed = 0;

	if (!ref->report)
		return print_requested_ref(ref, dest, count, porcelain, summary_width);

	for (report = ref->report; report; report = report->next) {
		struct ref *view = alloc_ref(report->ref_name ? report->ref_name : ref->name);
		memcpy(view, ref, offsetof(struct ref, name));
		if (report->old_oid)
			oidcpy(&view->old_oid, report->old_oid);
		if (report->new_oid)
			oidcpy(&view->new_oid, report->new_oid);
		view->forced_update |= report->forced_update;
		printed += print_requested_ref(view, dest, count + printed, porcelain, summary_width);
		free(view);
	}
	return printed;
}
