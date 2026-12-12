# Baseline ACK 6.12 — provenance dan keputusan

Tanggal pembuatan scaffold: 12 Desember 2026. Track baru ini dibuat atas
instruksi user (`klee-ack612-kernel`), terpisah dari branch lama
`klee-bsp-c` dan dari baseline MiCode 6.6.89
(`KazeTheLight/klee-micode-kernel`). Struktur repo mengikuti pola
`ramabondanp/x6871-kernel-manifest` (manifest root + script build +
satu `boot.img`); patch, loader, daftar modul, dan resep flash X6871
tidak disalin — perangkat (MT6895 vs MT6899 klee) dan versi kernel
(6.18 vs ACK 6.12) berbeda.

## Input immutable

| Input | Revisi |
| --- | --- |
| ACK manifest | `1e6983be370c1baf010f37ca80f93abb419ebc39` |
| ACK superproject | `2c07347c0ec2ca7279532fbd85f4958302d4ef4c` |
| `common` (6.12.97) | `8c858c091ead4fcade4e3b5f072d6e791484e802` |
| `build/kernel` (Kleaf bzlmod) | `49c23544dbfb75daa8adef329cb0d01b84d2a6ab` |
| `prebuilts/clang/host/linux-x86` (r536225) | `77c95e8253c2c82ffd4fee92c0ad9f5ac1e8ca04` |
| `prebuilts/kernel-build-tools` | `811c6e2938d53b3c318d7635b03931601a68c765` |
| Repo launcher | `83eb32ef8758d5f89bdc7237b7513e40cadd1409` (SHA-256 `34adaa763e3e87cee4d19f426d77163e21c96e6a9aa2fd74b83b1854162b33c3`) |

Fakta source yang diverifikasi dari Gitiles pada pin di atas:
`common/Makefile` menyatakan 6.12.97; `common` tidak memiliki
`.bazelignore` root (karena itu link workspace hanya tiga dari
`build/kernel`: `tools/bazel`, `MODULE.bazel`, `WORKSPACE.bzlmod`);
`kleaf/docs/release.md` mewajibkan `--config=release`;
`kleaf/bzlmod/bazel.MODULE.bazel` memetakan sembilan modul bzlmod ke
path lokal (`external/...`), yang menentukan sebagian selection sync.

## Lock dan manifest yang dihasilkan

Kolektor lokal (di luar repo ini) mengunduh ulang `default.xml`,
`.supermanifest`, launcher Repo, dan seluruh tree superproject dari
Gitiles pada pin immutable, memverifikasi binding manifest
`common-android16-6.12`, memetakan 50 gitlink project, lalu:

- memilih **28 project** untuk `//common:kernel_aarch64`;
- mengecualikan **22 project** dengan alasan per project di
  `ci/inputs.lock.json` (`excluded_aosp_projects`): empat
  `common-modules/*` (build terpisah), GBL-only (`bootable/*`,
  `arm-trusted-firmware`, `fuchsia_sdk`, `system/core`, rust crates,
  `boringssl`, `compiler-rt`, `dtc`, `libufdt`, `open-dice`,
  `elfutils`, `googletest`), `test/ltp`, serta `tools/mkbootimg` dan
  `external/avb` (packaging memakai tool ter-pin ter-vendor di
  `ci/packaging/`);
- menghasilkan `default.xml` (SHA-256 di lock) tanpa elemen
  superproject runtime, semua revisi SHA penuh, `clone-depth=1`;
- memverifikasi setiap respons Gitiles yang diunduh ulang memiliki
  hash identik dengan snapshot terarsip `ack-ci-inputs.json`
  (koleksi 11 Desember 2026 pada pin yang sama).

## Keputusan build

- Target hanya `//common:kernel_aarch64_config` dan
  `//common:kernel_aarch64`, `--config=release`, bzlmod **aktif**
  (tidak ada `--noenable_bzlmod` seperti era WORKSPACE MiCode 6.6),
  `--repo_manifest` menunjuk resolved manifest hasil gate.
- Make goals target kernel harus persis
  `Image, Image.lz4, Image.gz, modules`; output Bazel berisi
  `.img`/DTB/vbmeta apa pun menggagalkan gate graph sebelum compile.
- Export hanya delapan file allowlist + `kernel.config`.
- Packaging (`boot.img`) adalah step terpisah sesudah export berhasil,
  memakai `Image.lz4` yang hash-nya dicocokkan dengan manifest export,
  release diambil dari banner `Image`, layout 64 MiB stock klee,
  salt footer = SHA-256 `Image.lz4`, salt sertifikat `d00df00d`,
  signer testkey publik saja.

## Batasan yang masih terbuka

- Baseline ini belum membuktikan compile ACK 6.12 di runner standard
  (kapasitas disk/RAM, kelengkapan selection 28 project untuk closure
  Bazel, dan perilaku Kleaf bzlmod pada pin ini dibuktikan run pertama).
- Belum ada BSP klee (donor device/vendor MT6899 masih berupa audit),
  tidak ada modul 6.12, tidak ada ABI comparison penuh, dan tidak ada
  identitas Halcyon exact (revisi ROM/firmware/vendor) untuk fase
  integrasi/packaging lanjutan.
- `boot.img` kernel-only dapat gagal boot dengan modul/userspace stock
  6.6; hasil run tidak boleh dibaca sebagai klaim Android boot.
- Private key Xiaomi stock tidak tersedia publik; kepercayaan bootloader
  terhadap `boot.img` testkey bergantung verification state device.
