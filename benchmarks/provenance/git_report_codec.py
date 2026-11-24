"""Construct a report writer using the older Git hook reader and the legacy writer."""
import re


def c_function(source, declaration):
    start = source.index(declaration)
    return source[start:source.index("\n}", start) + 2]


def report_writer(receiver, header):
    record = c_function(header, "struct ref_push_report {")
    fields = re.findall(r"\b(\w+)(?::1)?;", record)
    # Find wire keys attached to stored report fields. A command-local effect
    # such as "fall-through" is outside that record and has no outgoing field.
    start = receiver.index('if (!strcmp(key, "refname"))')
    chain = receiver[start:receiver.index("continue;", start)]
    options = re.split(r'(?:else )?if \(!strcmp\(key, "([\w-]+)"\)', chain)
    codecs = {}
    writes = []
    for key, body in zip(options[1::2], options[2::2], strict=True):
        assignment = re.search(r"report->(\w+) = ([^;]+);", body)
        if not assignment:
            continue
        field, operation = assignment.groups()
        member = "report->" + field
        if operation == "xstrdup_or_null(val)":
            kind, fmt, arg = "string", " %s", ", " + member
        elif re.fullmatch(r"oiddup\(&\w+\)", operation) and "parse_oid_hex(val," in body:
            kind, fmt, arg = "object_id", " %s", ", oid_to_hex(" + member + ")"
        elif operation == "1":
            kind, fmt, arg = "flag", "", ""
        else:
            raise ValueError("unsupported report reader: " + operation)
        codecs[field] = (key, kind)
        writes.append(f'if ({member})\n\t\t\t\t\tpacket_buf_write(&buf, "option {key}{fmt}\\n"{arg});')
    if len(fields) != len(codecs) + 1 or set(fields) != {*codecs, "next"}:
        raise ValueError(("unaccounted report fields", fields, codecs))
    old = c_function(receiver, "static void report(")
    success = re.search(r'if \(!cmd->error_string\)\s*(packet_buf_write\(&buf, "ok %s\\n",\s*cmd->ref_name\);)', old)
    write_ok = success[1]
    body = "\n\t\t\t\t".join(writes)
    new = old[:success.start()] + f"""if (!cmd->error_string) {{
			struct ref_push_report *report = cmd->report;
			do {{
				{write_ok}
				if (!report)
					break;
				{body}
				report = report->next;
			}} while (report);
		}}""" + old[success.end():]
    return new.replace("static void report(", "static void report_v2(", 1), codecs
