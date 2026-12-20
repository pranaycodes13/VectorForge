# VectorForge — RC3 Residual HIGH CVE Owner Risk Acceptance Record

**Target Image:** `vectorforge-api:15.6.26-rc3`  
**Immutable Image ID:** `sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb`  
**Baseline Scan:** Trivy `v0.77.0`, DB `v2` (`UpdatedAt: 2026-12-19T13:11:26.326022121Z`)  
**Distinction Notice:** Trivy reports **`51` individual binary-package HIGH finding records** across **`15` unique CVEs** (all in `7` Debian Trixie 13.8 source packages: `util-linux`, `sqlite3`, `ncurses`, `systemd`, `acl`, `dpkg`, `perl`). Repeated binary-package rows share the same underlying CVE.  
**Overall Approval Status:** **`PENDING` (HOLD FOR EXPLICIT OWNER APPROVAL OR UPSTREAM DEBIAN FIXES)**

> **Governance Rule:** Every CVE below is initialized to `PENDING`. Neither automated milestone execution nor local fixture success constitutes approval. Do not promote `vectorforge-api:15.6.26-rc3` to public production unless each CVE below is explicitly marked `ACCEPTED` by an authorized owner or remediated by an upstream Debian Trixie package update.

---

## Summary Table (15 Unique CVEs / 51 Binary Package Findings)

| # | CVE | Source Pkg (Binary Count) | Installed Version | CVSS | Network Exposure Required | Debian Trixie Status | Decision |
|---:|---|---|---|---|---|---|---|
| 1 | `CVE-2026-76642` | `util-linux` (9) | `1:2.41.5-0+deb13u1` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 2 | `CVE-2026-78408` | `util-linux` (9) | `1:2.41.5-0+deb13u1` | `7.9` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 3 | `CVE-2026-78409` | `util-linux` (9) | `1:2.41.5-0+deb13u1` | `7` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 4 | `CVE-2026-78410` | `util-linux` (9) | `1:2.41.5-0+deb13u1` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 5 | `CVE-2026-91094` | `dpkg` (1) | `1.22.22` | `7.1` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 6 | `CVE-2026-54369` | `acl` (1) | `2.3.2-2+b1` | `7.1` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 7 | `CVE-2025-69720` | `ncurses` (4) | `6.5+20250216-2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 8 | `CVE-2026-119373` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 9 | `CVE-2026-119374` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 10 | `CVE-2026-119379` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 11 | `CVE-2026-119586` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 12 | `CVE-2026-154739` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 13 | `CVE-2026-154740` | `sqlite3` (1) | `3.46.1-7+deb13u2` | `7.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 14 | `CVE-2026-16742` | `systemd` (2) | `257.13-1~deb13u1` | `8.8` | No (`AV:L` local attack vector) | `vulnerable` (no fix) | `PENDING` |
| 15 | `CVE-2026-9538` | `perl` (1) | `5.40.1-6+deb13u1` | `7.5` | Yes (if Archive::Tar processes untrusted tarballs; CVSS AV:N, unused in VectorForge) | `vulnerable` (no fix) | `PENDING` |

---

## Individual CVE Risk Acceptance Records

### 1. CVE-2026-76642 (`util-linux` — 9 finding record(s))

- **CVE Identifier:** `CVE-2026-76642`
- **Affected Debian Source Package:** `util-linux`
- **Affected Binary Packages (9):** `bsdutils`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libuuid1`, `login`, `mount`, `util-linux`
- **Installed Version:** `1:2.41.5-0+deb13u1`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** util-linux: util-linux: failed external mount helper still runs privileged X-mount post-hooks
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local user with fstab-authorized mount or privileged operator running `nsenter --join-cgroup`.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `2.42.4-1 (fixed) / 2.42.4-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `cap_drop: ALL`, `no-new-privileges: true`, non-root UID 10001, read-only rootfs (mount/nsenter cannot elevate inside hardened container).
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `util-linux` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 2. CVE-2026-78408 (`util-linux` — 9 finding record(s))

- **CVE Identifier:** `CVE-2026-78408`
- **Affected Debian Source Package:** `util-linux`
- **Affected Binary Packages (9):** `bsdutils`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libuuid1`, `login`, `mount`, `util-linux`
- **Installed Version:** `1:2.41.5-0+deb13u1`
- **Severity & CVSS:** `HIGH` — Score `7.9` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:R/S:C/C:N/I:H/A:H`)
- **Affected Code / Component:** util-linux: util-linux: nsenter --join-cgroup leaks root cgroup migration authority
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local user with fstab-authorized mount or privileged operator running `nsenter --join-cgroup`.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:R/S:C/C:N/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `2.42.4-1 (fixed) / 2.42.4-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `cap_drop: ALL`, `no-new-privileges: true`, non-root UID 10001, read-only rootfs (mount/nsenter cannot elevate inside hardened container).
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `util-linux` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 3. CVE-2026-78409 (`util-linux` — 9 finding record(s))

- **CVE Identifier:** `CVE-2026-78409`
- **Affected Debian Source Package:** `util-linux`
- **Affected Binary Packages (9):** `bsdutils`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libuuid1`, `login`, `mount`, `util-linux`
- **Installed Version:** `1:2.41.5-0+deb13u1`
- **Severity & CVSS:** `HIGH` — Score `7` (`CVSS:3.1/AV:L/AC:H/PR:L/UI:N/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** util-linux: util-linux: X-mount.subdir detached-tree resolution can escape via intermediate symlinks
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local user with fstab-authorized mount or privileged operator running `nsenter --join-cgroup`.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:H/PR:L/UI:N/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `2.42.4-1 (fixed) / 2.42.4-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `cap_drop: ALL`, `no-new-privileges: true`, non-root UID 10001, read-only rootfs (mount/nsenter cannot elevate inside hardened container).
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `util-linux` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 4. CVE-2026-78410 (`util-linux` — 9 finding record(s))

- **CVE Identifier:** `CVE-2026-78410`
- **Affected Debian Source Package:** `util-linux`
- **Affected Binary Packages (9):** `bsdutils`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libuuid1`, `login`, `mount`, `util-linux`
- **Installed Version:** `1:2.41.5-0+deb13u1`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** util-linux: util-linux: restricted bind mounts do not pin the source, allowing X-mount.owner/group/mode redirection
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local user with fstab-authorized mount or privileged operator running `nsenter --join-cgroup`.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `2.42.4-1 (fixed) / 2.42.4-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `cap_drop: ALL`, `no-new-privileges: true`, non-root UID 10001, read-only rootfs (mount/nsenter cannot elevate inside hardened container).
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `util-linux` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 5. CVE-2026-91094 (`dpkg` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-91094`
- **Affected Debian Source Package:** `dpkg`
- **Affected Binary Packages (1):** `dpkg`
- **Installed Version:** `1.22.22`
- **Severity & CVSS:** `HIGH` — Score `7.1` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:N/I:H/A:H`)
- **Affected Code / Component:** dpkg: dpkg: Arbitrary file modification or deletion via symlink traversal in quilt packages
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Operator unpacking untrusted `.dsc`/quilt source package at runtime.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:N/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `1.23.12 (fixed) / 1.23.12 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `dpkg-source` is never invoked at runtime; rootfs is read-only under non-root UID 10001.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `dpkg` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 6. CVE-2026-54369 (`acl` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-54369`
- **Affected Debian Source Package:** `acl`
- **Affected Binary Packages (1):** `libacl1`
- **Installed Version:** `2.3.2-2+b1`
- **Severity & CVSS:** `HIGH` — Score `7.1` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:N`)
- **Affected Code / Component:** acl: Symlink traversal privilege escalation via libacl functions
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local attacker able to swap path components processed by a privileged caller.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:N`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `2.4.0-1 (fixed) / 2.4.0-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** Read-only rootfs, non-root UID 10001, `no-new-privileges`, `cap_drop ALL`, bounded `noexec,nosuid` `/tmp`.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `acl` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 7. CVE-2025-69720 (`ncurses` — 4 finding record(s))

- **CVE Identifier:** `CVE-2025-69720`
- **Affected Debian Source Package:** `ncurses`
- **Affected Binary Packages (4):** `libncursesw6`, `libtinfo6`, `ncurses-base`, `ncurses-bin`
- **Installed Version:** `6.5+20250216-2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** ncurses: ncurses: Buffer overflow vulnerability may lead to arbitrary code execution.
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local invocation of `infocmp` with crafted input.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `6.6+20260608-2 (fixed) / 6.6+20260608-2 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** Non-root UID 10001, read-only rootfs, no-new-privileges, ALL capabilities dropped, no SSH/shell ingress.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `ncurses` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 8. CVE-2026-119373 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-119373`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7` (`CVSS:3.1/AV:L/AC:H/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: sqlite: Denial of service via heap-based buffer overflow in FTS5
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:H/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (fixed) / 3.55.0-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 9. CVE-2026-119374 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-119374`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: sqlite: Arbitrary code execution via corrupted FTS5 index
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (fixed) / 3.55.0-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 10. CVE-2026-119379 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-119379`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: sqlite: Arbitrary code execution via crafted session changesets
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (fixed) / 3.55.0-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 11. CVE-2026-119586 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-119586`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: sqlite: Arbitrary command execution via .recover command
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (vulnerable) / 3.55.0-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 12. CVE-2026-154739 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-154739`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: SQLite: Arbitrary code execution via heap buffer overflow in FTS5 NEAR queries
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (vulnerable) / 3.55.0-1 (vulnerable)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 13. CVE-2026-154740 (`sqlite3` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-154740`
- **Affected Debian Source Package:** `sqlite3`
- **Affected Binary Packages (1):** `libsqlite3-0`
- **Installed Version:** `3.46.1-7+deb13u2`
- **Severity & CVSS:** `HIGH` — Score `7.8` (`CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`)
- **Affected Code / Component:** sqlite: sqlite: Arbitrary code execution via heap buffer overflow in FTS5
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Attacker must supply malicious SQLite DB, FTS5 MATCH/NEAR query, or session changeset to SQLite.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `3.54.1-2 (vulnerable) / 3.55.0-1 (vulnerable)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** PostgreSQL-only persistence, read-only rootfs, non-root UID 10001, cap_drop ALL.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `sqlite3` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 14. CVE-2026-16742 (`systemd` — 2 finding record(s))

- **CVE Identifier:** `CVE-2026-16742`
- **Affected Debian Source Package:** `systemd`
- **Affected Binary Packages (2):** `libsystemd0`, `libudev1`
- **Installed Version:** `257.13-1~deb13u1`
- **Severity & CVSS:** `HIGH` — Score `8.8` (`CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H`)
- **Affected Code / Component:** systemd: systemd-homed: Local privilege escalation via missing home-record signature verification
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Local logged-in `systemd-homed`-managed user.
- **Attack Vector:** Local (`AV:L`) per CVSS vector `CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H`
- **Network Exposure Required:** No (requires local execution/file/mount precondition)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `262.2-1 (fixed) / 263-1 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** `systemd-homed` absent/not running; container runs single Uvicorn PID under non-root UID 10001, read-only rootfs, no-new-privileges.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `systemd` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`

### 15. CVE-2026-9538 (`perl` — 1 finding record(s))

- **CVE Identifier:** `CVE-2026-9538`
- **Affected Debian Source Package:** `perl`
- **Affected Binary Packages (1):** `perl-base`
- **Installed Version:** `5.40.1-6+deb13u1`
- **Severity & CVSS:** `HIGH` — Score `7.5` (`CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H`)
- **Affected Code / Component:** perl-Archive-Tar: perl-Archive-Tar: Denial of Service via crafted tar header with large entry size
- **Reachability Assessment:** Not reachable via VectorForge HTTP API: VectorForge is a Python/FastAPI service backed strictly by PostgreSQL and Redis and does not invoke the vulnerable Debian binary/extension path.
- **Required Privileges:** Processing untrusted `.tar` file via Perl `Archive::Tar`.
- **Attack Vector:** Network (`AV:N`) per NVD/RedHat CVSS for Perl `Archive::Tar` parsing untrusted `.tar` archives
- **Network Exposure Required:** Yes if `Archive::Tar` parses network-supplied archives (unused in VectorForge)
- **Current Debian Security Status:** Debian Trixie `13.8`: `vulnerable` (`0` DSAs); fixed/tracked in `5.44.0-3 (fixed) / 5.44.0-3 (fixed)`.
- **Upstream Patch Exists in Trixie?:** `No` — No official Debian Trixie fix available yet (track trixie-security).
- **Existing Compensating Controls:** Perl is not invoked by the API; container memory bounded at `512m`.
- **Residual Business Impact:** Low practical likelihood inside the hardened container due to non-reachability and container isolation; if exploited via an unforeseen chain, potential container availability impact (`512m` memory cap) or local file/process impact scoped to UID `10001` on read-only rootfs.
- **Recommended Review / Expiration Date:** `2027-01-20` (30-day maximum exception window)
- **Recommended Remediation / Patch-Trigger Condition:** Immediately rebuild and promote RC4 once Debian `trixie` / `trixie-security` publishes a fixed `perl` version or an updated `python:3.13-slim-trixie` base digest includes the fix.
- **Decision:** `PENDING`  *(Allowed: `PENDING` / `ACCEPTED` / `REJECTED`)*
- **Approver:** `PENDING (Release / Security Owner signature required)`
- **Approval Date:** `PENDING`
- **Rationale:** `PENDING`
