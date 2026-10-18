# Syncslop licensing and provenance

Syncslop project source is licensed **GPL-3.0-only**, with copyright retained by
the Syncslop contributors. [LICENSE](../LICENSE) is the unmodified
[GNU GPL version 3 text](https://www.gnu.org/licenses/gpl-3.0.txt).
[NOTICE](../NOTICE) states the project license, preserves the earlier MIT grant,
and identifies external software. Earlier MIT-licensed copies retain their
existing permissions.

`SOURCE_EXPORT.json` records reviewed source origins and hashes. The visible
Git history identifies the project maintainer as its contributor. No vendored
Syncthing implementation or incompatible third-party project source was found
in the reviewed tree. The recorded export origins do not independently establish
ownership of material outside this repository.

The release builds retain upstream archives and their license notices:

| Component | Distribution | Upstream license |
| --- | --- | --- |
| Syncslop engine, app, web UI, build and install scripts | All packages and source | GPL-3.0-only; prior MIT notice retained |
| Python 3.13.16 embedded runtime | Windows ZIP, original runtime archive | PSF license and upstream notices in the archive |
| cryptography 50.0.2 | Windows ZIP, pinned wheel | Apache-2.0 OR BSD-3-Clause; license files retained in the wheel |
| cffi 2.0.0 | Windows ZIP, pinned wheels | MIT; AUTHORS and LICENSE retained in the wheels |
| pycparser 2.23 | Windows ZIP, pinned wheel | BSD-3-Clause; LICENSE retained in the wheel |
| OpenSSL bundled by upstream cryptography wheel | Within the original Windows wheel | Upstream OpenSSL and wheel notices retained |

Python, OpenSSH, OpenSSL, Linux, systemd, VPN software, Android, Termux, Java,
Android SDK tools, PyGObject, and Playwright installed separately retain their
own licenses. Signing keys and private device settings are never shipped.

The canonical release identity declares GPL-3.0-only. CI checks its consistency
with Python package metadata, the complete GNU text, and the copyright and
third-party notices. Artifact checks compare LICENSE and NOTICE bytes inside
the actual source, Android, agent, web, and portable engine packages. The Windows
builder preserves the original dependency archives instead of relicensing them.

Each release supplies the corresponding project source and build instructions.
Maintainers distributing modified versions must preserve relevant notices and
provide corresponding source under the GPL's applicable terms. Building your
own APK uses your own signing key; production signing keys stay private.
