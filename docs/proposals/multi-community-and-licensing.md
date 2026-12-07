# Proposal: many communities, licensed tiers, and a generic product

Status: **proposal for a future release, not approved** (owner 2026-12-07: "Write it up for a future release. We'll do that later potentially"). Nothing here changes the rules in CLAUDE.md until the owner decides; option B of part 1 in particular would change the single-tenant rule and needs a recorded decision first.

The owner asked three questions (2026-12-07, "questions, not instructions"):

1. What would it take for a management company to run several communities on it?
2. What would it take to sell it in gold, silver and bronze tiers, licensed for a set of features and a number of properties?
3. Much of it is specific to Oak Creek Farms. How could it become generic, to fit the two questions above?

## Where the portal stands today

- **Single-tenant by design.** One community per server: its own database, keys (`CREDENTIALS_KEK`), email domain, Stripe account, association inbox, Cloudflare zone and backups.
- **Already generic:**
  - Declaration rules are data with a citation (`community/rules.py`).
  - The Setup guide configures each community.
  - Name, letterhead and branding are settings.
  - Optional parts switch on and off on the Features page (`core/features.py`).
- **Already in place for running many servers:** releases, updates from release tags, backups and drills, and health checks are automated per server.
- **Data access** goes through one scoping layer (`core/scoping.py`) and one permission map (`core/policy.py`).
- **Still specific:**
  - "Oak Creek" in about 15 code and template files outside demo data and tests;
  - Pennsylvania law (68 Pa.C.S., the Uniform Planned Community Act) in about 40;
  - the assumption of a planned community of homes on lots;
  - demo and test data built around one community.

## 1. A management company running many communities

### Option A (recommended): one portal per community, plus a company console

- **Separation:** each community keeps its own server or container, database, keys and accounts, exactly as today. One community's data, keys or mistakes cannot reach another's.
- **A new company console**, a separate application:
  - lists every community with its health, release version, update status, backups and drills, storage, and open work counts (no owner data);
  - starts updates, within each community's own rules (Server tasks stay the place where a server changes);
  - creates a new community: one guided flow that creates the server, its secrets, DNS and tunnel, and hands the board a first sign-in;
  - signs the company's staff in once to the console, which links into each portal. Each portal still decides what that person may do there, as manager (who never decides) or as sysadmin.
- **Fits existing rules:** "the manager never decides" suits a management company. The company runs the work, and each board keeps its decisions, two-person rules and own-matter recusal.
- **Rough size:** 4 to 8 weeks.
- **Open questions:**
  - Where do the servers run (one host with containers, or a VM each)?
  - Who holds each community's Stripe and email accounts (the association or the company)?
  - Is the company's staff sign-in its own identity provider or the portal's passkeys?

### Option B: one shared portal holding many communities

- **What changes:**
  - every record carries its community;
  - every query, the database's row-level protections, the append-only triggers and the audit log respect it;
  - every per-community key is separated: Stripe, email, inbox, Cloudflare, AI, SimpleFIN and the print-and-mail services.
- **The risk:** one missed place shows one community's data to another, the worst failure for an HOA product.
- **Rough size:** 3 to 6 months, plus a full security re-review.
- **It changes the CLAUDE.md single-tenant rule.** Not recommended unless hosting costs at a large scale demand it.

## 2. Gold, silver and bronze licences

- **Tiers:** each feature in `core/features.py` gets a tier (bronze, silver or gold); the tier list and prices are a business decision.
- **A licence file**, signed with the publisher's private key (for example Ed25519), holds:
  - the community;
  - the tier;
  - any features added on;
  - the number of homes allowed;
  - the start and end dates.

  The portal checks the signature itself with the public key built into the release; there is no call home. A sysadmin uploads it on Keys and connections or Server tasks, audited and with the board told.
- **Enforcement:**
  - Features above the tier cannot be switched on; the Features page says which tier includes them.
  - Loading more homes than licensed is refused with a clear message; homes already loaded are never removed.
- **What a licence must never do:** an expired or downgraded licence never locks away records, the books, legal notices, records requests, votes in progress or the audit log. At worst they become read-only with a notice and a grace period. Associations have legal obligations that a licence cannot switch off.
- **Outside the portal:** selling, invoicing and issuing licences (a small storefront, or the company console from option A).
- **Rough size:** 3 to 5 weeks.
- **Open questions:**
  - Which features go in which tier?
  - How many homes per tier, and is pricing per home?
  - The grace period length.
  - Whether the trial or demo is a tier.

## 3. Making it generic

- **Community name and examples:** replace the roughly 15 hard-coded "Oak Creek" defaults and examples with settings or neutral wording. A test refuses the name outside demo data. *Small.*
- **State law packs:** move the Pennsylvania rules into a jurisdiction pack, with Pennsylvania as the first. A pack covers notice periods and methods, electronic-notice consent, resale certificate contents and fees, records-request rules, meeting and quorum defaults, lien and collection steps, and the statutory citations. The Setup guide picks the state. Each new state is a legal research job plus a pack, reviewed by a lawyer in that state. *1 to 2 weeks per state.*
- **Community type:** a setting for planned community (homes on lots, today) or condominium (units, common elements, condominium law); cooperatives later. Some screens and words change with it: lot vs unit, plat vs plan, common area vs common element.
- **Demo and test data:** several sample communities (different states, sizes and types) instead of one, so every change is tested against more than one setup. The persona suite runs against each.
- **Rough size:** 6 to 10 weeks for Pennsylvania plus one more state and the community type setting.

## Suggested order

1. **Generic first (part 3):** it also makes a single-community sale to another association possible.
2. **Licences (part 2).**
3. **The company console (part 1, option A).**

Together, roughly 4 to 6 months of steady work before a second community could be onboarded with a management company on top.

## Decisions the owner would make first

- One portal per community (option A) or a shared portal (option B).
- The first states after Pennsylvania, and whether condominiums are in scope.
- The tier list, home limits and licence terms, including what an expired licence leaves usable.
- Hosting and who holds each community's accounts.
