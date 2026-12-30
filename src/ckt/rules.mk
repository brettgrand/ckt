# Targets that ckt adds to debian/rules, for all flavours. Read after debian/rules.

# "." is the kernel image and all modules.
ckt_goals = $(if $(filter .,$(CKT_COMPILE)),$(call custom_override,build_image,$*) modules) \
	$(filter-out .,$(CKT_COMPILE))

.PHONY: ckt-compile ckt-binary

ckt-compile: $(addprefix ckt-compile-,$(flavours))

ckt-compile-%: $(stampdir)/stamp-prepare-%
	$(kmake) O=$(builddir)/build-$* $(conc_level) $(ckt_goals) \
		$(if $(filter %.ko,$(CKT_COMPILE)),MODPOST=$(CKT_MODPOST))

# Like binary-debs, but without the tools that are the same for all flavours.
ckt-binary: $(addprefix binary-,$(flavours))
