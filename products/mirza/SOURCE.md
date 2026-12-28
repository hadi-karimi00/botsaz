# MirzaBot attribution

MirzaBot © 2025 MirzaBot and contributors, https://github.com/mahdiMGF2/mirzabot
Version 0.9.5 at commit `212cad39205fd8fb5e2635b0f2e31b3a9de79f59`.
See [LICENSE](src/LICENSE) and [NOTICE](src/NOTICE). The upstream name is retained for attribution.
This distribution is a modified hosting adaptation. The seller lists the service under a separate descriptive name.

The vendored tree excludes Git metadata, ignore rules and the interactive install directory.
Composer resolves the included lockfile. The [adapter](platform/configure.php) supplies per-install
configuration, scopes the web app and storage to its path, initializes the schema via db/bootstrap.php
and validates the Telegram webhook secret header alongside Telegram IP checks. The seller registers the webhook.
The image uses the supervisor, PHP settings and storage helper from ../faoxima/platform.
The adapter is distributed under AGPL-3.0-or-later. Publish the exact deployed sources and keep the
source link in the adapted Mini App current if you deploy a fork.

The seller lists the adaptation as «سرویس‌یار». Send /about for attribution and
use the Telegram menu button after registration to launch the Mini App. The [adapter](platform/miniapp.php)
sets the router base to the instance path. The [upgrade helper](repair.sh) patches
existing managed containers of this release without starting stopped instances.

The runtime adapter also scopes web-panel cookies, keyboard requests and API
documentation to the instance, and adapts agent webhook paths. The original notification and payment code is used unchanged. See the [product verification report](../../docs/product-audit-fa.md).
