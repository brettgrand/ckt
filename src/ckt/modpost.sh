#!/bin/sh
# Stands in for modpost when only some modules are compiled.
#
# The kernel then only looks for symbols in vmlinux and those modules, and replaces
# Module.symvers with what it found. Add the symbols of all other modules, as of the
# last full build, and keep Module.symvers.
set -e

symbols=ckt.symvers.in
: > "$symbols"
if [ -f Module.symvers ]; then
	# modules.order lists the modules to compile, as "path/name.o".
	awk -F '\t' '
		FNR == NR { sub(/\.k?o$/, ""); skip[$0]; next }
		$3 != "vmlinux" && !($3 in skip)
	' modules.order Module.symvers > "$symbols"
fi

for argument; do
	shift
	[ "$argument" = Module.symvers ] && argument=ckt.symvers
	set -- "$@" "$argument"
done
exec scripts/mod/modpost -i "$symbols" "$@"
