#!/bin/sh
# Exercise Git's native helper-status producer and consumer over local transport.
# The harness submits a single push command and forwards the status unmodified.
set -eu
while IFS= read -r cmd
do
	case "$cmd" in
	capabilities) printf 'push\n\n' ;;
	'list for-push'|list)
		"$COCTRA_BRIDGE/git" --git-dir="$2" for-each-ref '--format=%(objectname) %(refname)'
		printf '\n' ;;
	'push '*)
		IFS= read -r end
		test -z "$end"
		"$COCTRA_BRIDGE/git" --exec-path="$COCTRA_BRIDGE" send-pack --helper-status --receive-pack="$COCTRA_RECEIVER" "$2" "${cmd#push }"
		printf '\n' ;;
	'') exit 0 ;;
	*) exit 1 ;;
	esac
done
