# Third-party code and attribution

The integrated cloud adapter is derived from **LinkSwift** by hmjz100 and 油小猴:
https://github.com/hmjz100/LinkSwift and the imported development copy at
https://github.com/shanhaiguanwu/FetchDock/tree/main/upstream/LinkSwift .

LinkSwift version 1.1.4 was imported on 2026-10-29. The TDM integration adds the
extension runtime, background/native cloud requests, and one-click task delivery.
Its existing platform adapters and original author notices are retained.
The combined extension containing this derivative is distributed under
**AGPL-3.0-or-later**; see `cloud/LICENSE`. Corresponding source includes
`upstream/LinkSwift-adapter/LinkSwift.user.js`, `tools/build_cloud.py`, the extension sources,
`fetchdock/cloud_request.py`, `fetchdock/cloud_policy.json`, and `fetchdock/native_host.py` in this project.

The local bundle includes these MIT-licensed dependencies, with their notices preserved:

| Dependency | Version | Source | License file |
|---|---|---|---|
| jQuery | 3.6.0 | https://github.com/jquery/jquery | vendor/jquery-LICENSE.txt |
| SweetAlert2 | 11.4.8 | https://github.com/sweetalert2/sweetalert2 | vendor/sweetalert2-LICENSE.txt |
| SweetAlert2 dark theme | 5.0.26 | https://github.com/sweetalert2/sweetalert2-themes | vendor/sweetalert2-LICENSE.txt |
| js-md5 | 0.7.3 | https://github.com/emn178/js-md5 | vendor/md5-LICENSE.txt |

All executable dependencies are bundled locally. Cloud responses are parsed as
data; the extension does not download and execute remote JavaScript.
