/* The two private copy routines and both release routines come from Git.
 * Use ordinary heap allocation; this fixture does not install allocator hooks. */
#include "reftable/record.c"

char *xstrdup(const char *s)
{
	char *v = strdup(s);
	assert(v);
	return v;
}
void *reftable_malloc(size_t n) { return malloc(n); }
void reftable_free(void *p) { free(p); }

static char *sample(int kind)
{
	return kind == 0 ? NULL : xstrdup(kind == 1 ? "" : "value");
}

static void check_copy(const char *src, const char *dst)
{
	if (src)
		assert(dst && src != dst && !strcmp(src, dst));
	else
		assert(!dst);
}

int main(void)
{
	for (int k = 0; k < 3; k++) {
		struct reftable_ref_record src = { 0 }, dst = { 0 };
		src.refname = sample(k);
		src.update_index = 19;
		dst.refname = xstrdup("prior");
		reftable_ref_record_copy_from(&dst, &src, 20);
		check_copy(src.refname, dst.refname);
		assert(dst.update_index == 19);
		reftable_ref_record_release(&dst);
		reftable_ref_record_release(&src);
	}
	for (int k = 0; k < 81; k++) {
		struct reftable_log_record src = { 0 }, dst = { 0 };
		src.value_type = dst.value_type = REFTABLE_LOG_UPDATE;
		src.refname = sample(k % 3);
		src.value.update.name = sample(k / 3 % 3);
		src.value.update.email = sample(k / 9 % 3);
		src.value.update.message = sample(k / 27);
		dst.refname = xstrdup("prior");
		dst.value.update.message = xstrdup("prior message");
		reftable_log_record_copy_from(&dst, &src, 20);
		check_copy(src.refname, dst.refname);
		check_copy(src.value.update.name, dst.value.update.name);
		check_copy(src.value.update.email, dst.value.update.email);
		check_copy(src.value.update.message, dst.value.update.message);
		reftable_log_record_release(&dst);
		reftable_log_record_release(&src);
	}
	printf("3 reference and 81 log copies\n");
	return 0;
}
