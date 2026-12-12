# ACK 6.12 klee baseline

- Build kernels and package boot.img only on GitHub Actions, never on the local host.
- Keep ACK kernel and build sources at their locked revisions, unpatched.
- Never modify, generate, repack, sign, or flash DTBO, device DTB, or
  standalone vbmeta partitions (`vbmeta`, `vbmeta_ab`, `vbmeta_system`,
  `vbmeta_vendor`). Preserve existing copies and embedded device DTB data.
  The user explicitly permits only the unmodified internal
  `drivers/of/empty_root.dtb` and its build intermediates to be generated
  and linked into the kernel on GitHub Actions. Do not export it separately,
  replace the device DTB, or write any partition.
- Build only the common configuration and kernel targets. No distribution
  target, BSP/modules, device operations, releases, or tags. Export kernel
  files through an explicit allowlist, not an output-directory wildcard.
- The single packaged `boot.img` is kernel-only with embedded AVB metadata
  regenerated using the public AOSP testkey. That is the only AVB in scope;
  standalone vbmeta partitions remain prohibited.
- Keep common compilation, packaging, customer BSP/modules, ABI/checker
  verification, recovery, Android boot, and peripherals as separate milestones.
- Keep provenance and limitations in docs and CI diagnostics. Do not store
  credentials, private headers, or credential-expanded Git configuration.
