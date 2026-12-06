Vexinter Community License (Source Available)
=========================================================

Copyright (c) 2026 Facundo Oyola and contributors

This software is distributed under the **Vexinter Community License**,
a source-available license. It permits non-commercial use only. It
does not convert to an open-source license on a fixed schedule; it
converts to the MIT License only if the project is abandoned (see
section 4).

---------------------------------------------------------------------
1. Grant of Rights
---------------------------------------------------------------------
You are granted a non-exclusive, worldwide, royalty-free,
non-sublicensable and non-transferable license to use the Software as
follows:

a) **Use the Software** in development, testing, evaluation,
   academic research or personal non-commercial environments.

b) **Run the Software** on machines under your control for internal
   non-commercial purposes.

c) **Study, modify and create derivative works** of the Source Code
   exclusively for the purposes permitted in (a) and (b).

d) **Distribute copies of the Source Code** (with or without
   modifications) provided you include this license file and the
   original copyright notices, and only for the purposes permitted
   in (a) and (b).

Each recipient of a copy of the Software receives this license
directly from the copyright holders; no one may grant further rights.
This license terminates automatically if you breach any of its terms,
and upon termination you must cease use and destroy all copies.

---------------------------------------------------------------------
2. Non-Commercial Use Restriction
---------------------------------------------------------------------
You **MAY NOT** use the Software or any derivative work thereof for
**commercial purposes**, including but not limited to:

- Offering the Software as a service (SaaS), managed platform, or
  hosted service to third parties, whether free or paid.
- Incorporating the Software into a product or service that you sell,
  license, rent or commercially distribute.
- Using the Software to process data or run workloads on behalf of
  clients or third parties in exchange for economic compensation.
- Using the Software **internally within a for-profit organization**
  to automate, support or operate that organization's own business
  processes, products or services.
- Redistributing the Software (binaries or source code) as part of a
  competing commercial offering.

"Commercial use" means **any use by an entity that seeks or obtains an
economic benefit**, direct or indirect, in connection with the
Software, including internal business use, use in the production
environment of a revenue-generating organization, and use in
connection with paid services.

**Non-commercial use** is limited to: personal projects, hobby and
educational use, academic research, evaluation and testing, and use
by nonprofit or governmental entities for their exempt purposes.
**Evaluation by a for-profit entity** is permitted for up to 30
consecutive days; use beyond that period constitutes commercial use
and requires a commercial license.

---------------------------------------------------------------------
3. Exceptions and Clarifications
---------------------------------------------------------------------
- **Contributions:** by submitting a contribution (pull request) to
  the official repository you represent that you have the right to
  grant it, and you grant the copyright holders a perpetual,
  irrevocable, worldwide, royalty-free license, including the right to
  use, modify, sublicense and distribute the contribution, including
  in commercial offerings.

- This license **does NOT** restrict the use of the documented public
  API to interact with a commercially licensed instance. The only
  separately licensed client SDK is `@vexinter-ai/sdk` (TypeScript,
  on npm), distributed under the permissive MIT License and free to
  embed in any product. There is no separate Python SDK package: the
  Python client (`vexinter.remote`) and the task DSL (`vexinter.sdk`)
  ship inside the `vexinter` package itself and are governed by this
  license like the rest of the core.

- Running the Community edition does **not** include access to signed
  binaries, updates, private package registries, or commercial
  support, those require an active subscription (see the Terms of
  Service). Bundled adapters (e.g. Invoice Ninja) ship in the public
  repository and remain available under this license.

---------------------------------------------------------------------
4. Abandonment and Continuity
---------------------------------------------------------------------
This license does not convert to MIT on a fixed schedule. It remains
in force indefinitely while the project is maintained.

If the copyright holders cease commercial operation of the project,
or publicly abandon it, defined as no new public release for 24
consecutive months, this license automatically converts to the MIT
License for every version published under it, effective on the date
the abandonment condition is met. The conversion is self-executing
and irrevocable once triggered; no action by the copyright holders
is required.

This conversion applies to the public source code in the repository
only; it does not apply to the private `vexinter-pro` package, signed
binaries or other Commercial Services, which remain governed by the
Terms of Service. Business subscribers receive additional continuity
commitments under the Terms of Service.

Versions v0.6.0, v0.6.1 and v0.6.3 were published under the prior
edition of this license, which provided for automatic conversion to
the MIT License two years after each version's publication date
(2028-11-30, 2028-12-01 and 2028-12-04 respectively). Those versions
retain those terms. Versions published under this edition do not
convert on a fixed schedule; only the abandonment provision above
applies to them.

  ---------------------------------------------------------------
  WARNING
  ---------------------------------------------------------------
  The versions covered by the MIT conversion above (v0.6.0, v0.6.1
  and v0.6.3) are frozen snapshots. The copyright holders do NOT
  recommend deploying them as-is in production: they may contain
  defects, technical limitations and security vulnerabilities that
  have been addressed in later releases. The MIT grant makes this
  source code freely usable; it does not constitute a recommendation
  or a warranty of any kind. For production deployments, use a
  currently maintained release.
  ---------------------------------------------------------------

---------------------------------------------------------------------
5. Patent Grant and Third-Party Components
---------------------------------------------------------------------
- **Patent Grant:** for the uses permitted under this license, each
  copyright holder grants you a non-exclusive, worldwide, royalty-free
  patent license under patents they control that are necessarily
  infringed by the Software, limited to those uses.
- **Third-party components:** the Software may include or depend on
  third-party components that remain under their own licenses; those
  licenses govern the respective components and are not affected by
  this license.

---------------------------------------------------------------------
6. Disclaimer of Warranties and Limitation of Liability
---------------------------------------------------------------------
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NON-INFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN
ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

---------------------------------------------------------------------
Contact for Commercial Licenses
---------------------------------------------------------------------
To obtain commercial use rights, production deployment, SaaS,
redistribution, OEM or custom agreements, contact **sales@vexinter.com**.
Self-serve plans are available at https://vexinter.com/#pricing and
include signed official binaries (.whl), security updates, access to
the private `vexinter-pro` package, and support per SLA. See the Terms
of Service at https://vexinter.com/terms for full terms.
