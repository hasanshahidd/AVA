# CVE data for servers without internet: grype, trivy, KEV, EPSS

The scan images contain the CVE databases of the day they were built. This folder refreshes them once a month without
new images and without internet at the customer.

| Step | Where | Command |
|---|---|---|
| 1. Build the bundle | a machine with internet and the scan images, 12 GB free | `./fetch.sh /root/vulndata-work [windows_fixed_builds.json.gz]` |
| 2. Carry both files over | | `ava-vulndata-<date>.tar.gz` and `ava-vulndata-<date>.tar.gz.sha256` |
| 3. Install | the docker host, as root | `./refresh.sh ava-vulndata-<date>.tar.gz` |
| Look | the docker host | `./refresh.sh --status` |
| Go back | the docker host, as root | `./refresh.sh --rollback` |

`refresh.sh` checks every sha256, unpacks next to the live data, tries the new data with the installed grype and trivy,
and only then switches, in one step. If anything is wrong it stops and the old data stays in use. Running scans finish
with the data they started with; the next scan uses the new data. Nothing has to be restarted. When the installed
version is damaged, installing the same bundle again repairs it.

The `.sha256` file only proves that the bundle arrived intact, not who made it. The bundle's sha256 therefore also goes
into the release notes, which reach the customer by a separate way. Compare the two before installing.

The data lives in `/opt/ava-vulndata` on the docker host: about 8 GB per version, two versions are kept.
`refresh.sh` refuses to start unless 8 GB would still be free afterwards (for backups; `KEEP_FREE_MB` changes it). When the
backend runs in a container, mount the folder into the backend and the worker at the same path, read-only:

    - /opt/ava-vulndata:/opt/ava-vulndata:ro

- Folder missing or empty: scans use the databases inside the images. Those have no Java database: trivy then cannot check
  a container image with .jar files, and the Kubernetes scan says so. The folder is therefore a required part of the kit.
- Folder damaged, or made for another tool version: grype and trivy do not run, the scan says so and closes no findings.
- Data older than 45 days: the scan says how old it is.

The bundle also holds CISA's KEV list and the EPSS scores. They are used only when the server cannot download them.

`windows_fixed_builds.json.gz` (Microsoft's patch data) is optional. Without it, Windows update checks use the file in
`backend/data`, or say "could not be checked" if that is missing too.
