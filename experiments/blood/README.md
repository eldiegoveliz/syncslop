# Blood manifest comparison (experiment)

Can a [Blood](https://github.com/anomalyco/blood) program compare two device manifests and a
baseline exactly as Syncslop does, and is it faster? This folder answers that with synthetic data.
Nothing here is used by the app, its releases or its services.

## Result on the VAIO (2027-01-01)

`compare.blood` gave the same answer as Syncslop v0.4.6.23 in all 20,063 cases (seed 20270101). Median
time for the whole process with the input cached, and the peak memory:

| Paths | `production` | `memory` | Blood | Rounds |
| --- | --- | --- | --- | --- |
| 1,000 | 0.603 s, 29 MiB | 0.182 s, 18 MiB | 0.007 s, 3 MiB | 9 |
| 10,000 | 3.97 s, 65 MiB | 0.726 s, 37 MiB | 0.059 s, 8 MiB | 9 |
| 50,000 | 19.6 s, 239 MiB | 3.19 s, 123 MiB | 0.329 s, 34 MiB | 5 |
| 200,000 | 79.2 s, 885 MiB | 12.7 s, 442 MiB | 1.47 s, 137 MiB | 3 |

`production` and `memory` are the two Python times described below. The large sizes have fewer rounds
than the nine first planned, because the rounds differed little. These are not app sync times.

`scan.blood` is a read-only folder scanner. It matched `cloud.scan_tree` on 12 generated folders and did
not change them. It leaves the check for names that differ only in case to its caller. Blood is not
always faster here: Python's OpenSSL hashes large files faster.

| Folder, cached | Python | Blood |
| --- | --- | --- |
| 3,890 entries, 6.5 MB | 1.151 s | 0.174 s |
| 3,890 entries, 200 MB | 2.455 s | 2.111 s |
| Four files of 64 MiB | 1.992 s | 2.655 s |

## Build

Blood 0.0.30 needs an `x86-64-v3` CPU and the VAIO stops at `x86-64-v2`, so there the unmodified official
compiler runs under `qemu-x86_64 -cpu max`. The programs it builds with `BLOOD_CPU=generic` run natively,
and every time above is native. `toolchain.json` has the exact versions and checksums.

    BLOOD=COMPILER BLOOD_CC=CLANG ./build.sh        writes build/compare and build/scan

`COMPILER` is `blood`, or on an older CPU a script that runs `qemu-x86_64 -cpu max /path/to/blood "$@"`.

## Small check, any machine

    cd experiments/blood && python3 -B -m unittest test_harness && cd ../..
    python3 -B experiments/blood/run.py smoke [--candidate 'PROGRAM ARGUMENTS']

Without `--candidate` the plain Python engine stands in. About a minute on one slow core.

## Heavy run, VAIO only

It needs AC power, no other load and about 4 GiB of free memory. Commit first, then from the root of
the repository, as one job:

    BLOOD_CPU=generic TMPDIR=/tmp nice -n 19 ionice -c 3 python3 -B experiments/blood/run.py heavy \
      --candidate "$PWD/experiments/blood/build/compare" \
      --toolchain experiments/blood/toolchain.json --seed 20270101 --out /var/tmp/blood-20270101

It refuses to start on another machine, on battery, without `BLOOD_CPU=generic`, with an incomplete
toolchain record, or if `cloud.py` or `automation.py` differ from the reviewed v0.4.6.23 files. There
is no override and no fallback machine: if it refuses, stop and report. It runs every named case,
20,000 random cases, and then 1,000 to 200,000 paths for nine rounds.

`batches.py` does the same work in steps that can be interrupted, and made the results above. Finished
steps are skipped when the same command runs again:

    python3 -B experiments/blood/batches.py parity --out DIR --candidate PROGRAM --toolchain FILE
    python3 -B experiments/blood/batches.py timing --out DIR --candidate PROGRAM --toolchain FILE --size 50000 --rounds 5

The scanner has its own check, which makes its folders under `DIR`:

    python3 -B experiments/blood/scan_check.py --candidate "$PWD/experiments/blood/build/scan" --out DIR

`toolchain.json` needs `version`, `source` (exact release file), `sha256`, `verified_by` (how the
checksum or signature was checked) and `build_command`, which must set `BLOOD_CPU=generic`. That
variable is for building on older CPUs, so a default build could crash on the VAIO. The language is
pre-alpha: pin one release and do not follow updates during the experiment.

## Rules for the result

- **Same answer first.** Each case runs twice and must match byte for byte. Nothing is timed after
  a failure. Each size is checked again before timing, and a changed answer voids the timing.
- **Two Python times.** `production` runs the shipped functions: validate, drop `.git`, SQLite, plan.
  `memory` has the same rules without SQLite. Compare Blood with both; beating only `production` may
  just mean skipping the database.
- **Times cover the whole process**, including startup and the text format, which the app does not
  use. They are not app sync times. Scanning, hashing and the network usually matter more.
- **`.git` stays a server rule.** The candidate receives all three lists with `.git` in them and must
  drop it from all three. Never move that filter into a device worker: hidden files could look deleted.
- A match supports the cases tested. It is not a proof, and it does not approve production use.

## Format

Lines end in LF and fields are separated by one space. Paths are UTF-8 in lowercase hex.

    syncslop-compare 1
    S baseline COUNT
    F SIZE MTIME SHA256 PATH      file
    D MTIME PATH                  directory
    S left COUNT
    S right COUNT
    E

Entries can be in any order. Sizes are 0 to 2^63-1, with the same limit on each side's total; times are
signed 64-bit. Numbers have no `+`, leading zeros or `-0`. Counts have at most nine digits.

    syncslop-plan 1
    unchanged COUNT
    ACTION WAY SOURCE TARGET SIZE SOURCE_SHA TARGET_SHA BASE_SHA REASON PATH
    end

- `ACTION`: `put`, `mkdir`, `quarantine` or `conflict`. `WAY`: `lr` or `rl` (always `lr` when both changed).
- `SOURCE`, `TARGET`: `f`, `d` or `-`. `SIZE` and the hashes are `-` when they do not apply.
- `REASON`: `new`, `changed`, `deleted`, `types` or `both`.
- Operations are in order of the decoded UTF-8 bytes. Paths missing on both devices count as unchanged.

Bad input answers `invalid` and a newline, with exit code 0. That covers syntax, UTF-8, limits, duplicate
paths and unsafe paths (absolute, `..`, `.` parts except the single path `.`, empty parts, NUL), even under
`.git`. Any other exit code, a signal or a timeout is a failure.

## When something fails

`OUT/failures/CASE/` has the input, expected and actual output, errors, a reduced input and
`failure.json` with the seed, hashes and replay command. Keep the folder, then run:

    python3 -B experiments/blood/run.py replay OUT/failures/CASE/smallest.in --candidate PROGRAM

`report.json` records the commit, the seed, a hash of all cases and the candidate's hash. Seeds
give the same bytes on every Python version, and a test holds the expected hash.
