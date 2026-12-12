# ACK 6.12 klee kernel baseline + single boot.img

Manifest, CI, dan packaging untuk kernel **ACK `android16-6.12`**
(6.12.97) untuk POCO X8 Pro / REDMI Turbo 5 (`klee`). Repo ini
track **baru dan mandiri**; tidak berhubungan dengan branch lama
`klee-bsp-c` pada fork `android_device_xiaomi_klee-kernel`, dan tidak
memakai commit CI lamanya sebagai base.

Build dan packaging hanya boleh di **GitHub Actions**, bukan di host lokal.
Source ACK tidak diberi patch pada tahap baseline ini.

**Output run: satu artifact `boot.img` tunggal** — kernel-only,
layout partisi stock klee 64 MiB (header v4 + dua GKI certificate +
footer vbmeta embedded + footer AVBf), AVB ditandatangani ulang dengan
**AOSP testkey RSA4096 publik** karena private key Xiaomi stock tidak
tersedia. Artifact diagnostik terpisah memuat log, resolved manifest,
config, dan milestone tiap tahap. Ini **bukan** paket BSP/modul dan bukan
bukti boot.

## Referensi struktur: x6871-kernel-manifest

Struktur repo (manifest di root, script build/packaging, docs) mengikuti
pola [`ramabondanp/x6871-kernel-manifest`](https://github.com/ramabondanp/x6871-kernel-manifest)
yang diminta user sebagai referensi, diadaptasi untuk klee + ACK 6.12:

- **Diadaptasi:** manifest repo sebagai satu-satunya input sync, gate
  sebelum build, dan artefak akhir berupa satu `boot.img`.
- **Tidak disalin:** patch 6.18 X6871, loader single-boot initramfs,
  daftar modul MT6895, device profile, dan resep flash-nya. Perangkat
  dan versi kernel berbeda (klee MT6899 / ACK 6.12 vs X6871 MT6895 / 6.18).
  Single-boot bermuatan modul ala x6871 adalah fase BSP terpisah setelah
  baseline common ini terbukti; modul untuk 6.12 klee belum ada.

## Batas keselamatan

- Jangan mengubah, membuat, repack, sign, atau flash DTBO, DTB perangkat,
  atau partisi `vbmeta`/`vbmeta_ab`/`vbmeta_system`/`vbmeta_vendor`.
  Satu-satunya pengecualian DTB: intermediate internal
  `drivers/of/empty_root.dtb` dari source ter-pin yang tidak diubah,
  dibuat/ditanam saat kompilasi, tidak diekspor terpisah.
- AVB yang dibuat ulang hanya metadata **embedded di dalam `boot.img`**
  dengan testkey publik. Tidak ada partisi vbmeta terpisah yang dibuat,
  disalin, diubah, atau di-flash.
- Tidak ada operasi perangkat, release, atau tag dari workflow ini.
- Lulus compile+package tidak membuktikan penerimaan bootloader,
  kompatibilitas modul stock 6.6 dengan kernel 6.12, recovery, Android
  boot, atau fungsi periferal. Status tiap milestone dicatat terpisah
  di diagnostik run.

## Input yang dipin

| Input | Revisi |
| --- | --- |
| ACK manifest (`android16-6.12`) | `1e6983be370c1baf010f37ca80f93abb419ebc39` |
| ACK superproject | `2c07347c0ec2ca7279532fbd85f4958302d4ef4c` |
| Common di `common/` (6.12.97) | `8c858c091ead4fcade4e3b5f072d6e791484e802` |
| Build/Kleaf di `build/kernel/` (bzlmod) | `49c23544dbfb75daa8adef329cb0d01b84d2a6ab` |
| Clang r536225 (19.0.1) | `77c95e8253c2c82ffd4fee92c0ad9f5ac1e8ca04` |
| Kernel build tools | `811c6e2938d53b3c318d7635b03931601a68c765` |

[`ci/inputs.lock.json`](ci/inputs.lock.json) memuat seluruh 50 project
inventory dari gitlink superproject; manifest CI memilih 28 project
untuk target `//common:kernel_aarch64` (termasuk modul
`local_path_override` bzlmod Kleaf) dan mengecualikan 22 project dengan
alasan eksplisit (common-modules terpisah, dependensi GBL, test, dan
tools packaging yang di-vendor ter-pin di
[`ci/packaging/`](ci/packaging/PROVENANCE.md)). Revisi branch bergerak
tidak dipakai saat sync. Lock diturunkan segar dari superproject ter-pin
dan dicross-check terhadap snapshot Gitiles terarsip; lihat
[`docs/baseline.md`](docs/baseline.md).

## Alur CI

1. Tes helper dan validasi manifest/lock.
2. Policy gate memverifikasi `ci/build-policy.json`, target/goals, export
   allowlist, dan input immutable. Policy hilang/berubah berarti berhenti.
3. Repo ter-pin dan ber-hash, sync source immutable, resolved-manifest
   gate, pemeriksaan HEAD/clean state, symlink, versi kernel/toolchain,
   disk/RAM.
4. Package loading serta pemeriksaan hubungan kernel/config/environment
   dan make goals (tanpa output image/DTB dari target Bazel).
5. Konfigurasi `//common:kernel_aarch64_config`, lalu kompilasi
   `//common:kernel_aarch64` dengan `--config=release` (bzlmod aktif),
   `--jobs=2 --make_jobs=2`, tanpa mengubah defconfig atau menonaktifkan
   pemeriksaan KMI target.
6. Export delapan file kernel yang diizinkan + config + hash.
7. Packaging satu `boot.img` dari `Image.lz4` terverifikasi
   (`ci/package_boot.py`, mkbootimg/avbtool ter-pin, testkey publik),
   diverifikasi digest + `avbtool verify_image`, diunggah sebagai
   artifact tunggal `klee-ack612-boot-*`.

Trigger hanya `workflow_dispatch`, runner standard `ubuntu-24.04`,
permission `contents: read`, action SHA dipin, build dingin tanpa cache,
tanpa host cleanup otomatis atau fallback runner berbayar. Resource
snapshots bukan pengukuran peak RAM.

## Pemeriksaan lokal yang aman

Perintah ini hanya menguji helper dengan fixture/mock; tidak menjalankan
toolchain, Repo, kompilasi kernel, atau packaging:

```text
python -m unittest discover -s ci -p 'test_*.py' -v
python ci/ack612_ci.py validate
```

Lihat [catatan baseline](docs/baseline.md) dan
[run GitHub Actions](https://github.com/KazeTheLight/klee-ack612-kernel/actions/workflows/ack612-boot.yml).
