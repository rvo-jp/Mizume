/* Exercise the original private function directly. Packet framing and transport
 * are outside this fixture; the arguments below are decoded status lines. */
#include "send-pack.c"
#undef error
int error(const char *message, ...) { abort(); }
void warning(const char *message, ...) { abort(); }
int starts_with(const char *s, const char *prefix)
{
	return !strncmp(s, prefix, strlen(prefix));
}
struct ref *find_ref_by_name(const struct ref *r, const char *name)
{
	return r && !strcmp(r->name, name) ? (struct ref *)r : NULL;
}
char *xstrdup(const char *s)
{
	char *result = strdup(s);
	assert(result);
	return result;
}
static char *lines[3];
static unsigned cursor;
char *packet_read_line(int fd, int *len) { return lines[cursor++]; }

int main(int argc, char **argv)
{
	assert(argc == 4);
	struct ref *ref = calloc(1, sizeof(*ref) + 16);
	assert(ref);
	strcpy(ref->name, "refs/heads/a");
	ref->status = REF_STATUS_EXPECTING_REPORT;
	char *prior = strcmp(argv[1], "null") ? xstrdup(argv[1]) : NULL;
	ref->remote_status = prior;
	char line[64];
	int ok = !strcmp(argv[3], "ok");
	int present = strcmp(argv[2], "null") != 0;
	snprintf(line, sizeof(line), "%s refs/heads/a%s%s",
		 argv[3], present ? " " : "", present ? argv[2] : "");
	lines[0] = "unpack ok";
	lines[1] = line;
	assert(receive_status(0, ref) == (ok ? 0 : -1));
	assert(ref->status == (ok ? REF_STATUS_OK : REF_STATUS_REMOTE_REJECT));
	assert(cursor == 3);
	const char *value = ref->remote_status;
	if (present)
		assert(value && value != prior && !strcmp(value, argv[2]));
	else if (value)
		assert(value == prior);
	printf("%s%s\n", value ? "value:" : "null", value ? value : "");
	if (prior != value)
		free(prior);
	free(ref->remote_status);
	free(ref);
}
