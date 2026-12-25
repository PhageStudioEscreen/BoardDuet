#!/bin/sh
# Finder entry point. The same launcher also works on Linux.
exec /bin/sh "$(dirname "$0")/BoardDuet.sh" "$@"
