# Automatic timeline research

The existing `research_google_intake_pricing` task accepts `comprehensive=True`.
Beat runs this mode every five minutes, processing at most two items per batch.
It uses `pricing_research_jobs`, sessions and comparable evidence, plus the
existing photo analyser, AI reservation ledger and pricing scorer. No migration.

Coverage includes intake_head_slate, google_photos_album and recovered photo
inventory, including records already awaiting review. Archived/rejected/sold
records are excluded. Unvisited items run first; complete research waits 14 days,
provider/identity gaps six hours, and interrupted attempts one hour. A PostgreSQL
advisory lock serializes automatic research across workers.

The application attempts Google Lens upload, Google Shopping, retailer/marketplace
searches, eBay Sold Items searches and eBay Browse asking comparisons. Browser
challenges remain recorded blockers. Retail search observations are reference
leads, not sold transactions. Sold cards require a recent explicit date and no
unknown Best Offer amount. The existing scorer additionally validates identity,
condition and shipping. Price replacement requires at least three accepted
verified sold observations, a completed photo identity review, and a machine-owned
unpublished draft. Changes retain their prior values in listing revisions.
Operator-owned fields, explicit manual prices, approvals and marketplace records
are protected. This task never publishes or revises remote marketplace listings.

Photo API calls retain configured daily ceilings and eligibility admission.
Successful batch responses are cached on existing request reservations for
multi-day resumption. Unknown provider usage is conservatively charged at the
reserved ceiling. The scheduler retries after UTC reset without lifting limits.

## Production blockers observed before deployment

- Complimentary project eligibility is configured false; paid spend is false.
  Keep both safeguards until the operator confirms the actual project is
  eligible and funded. Browser research can run independently.
- Current paired extension device 114 last checked in December 30, 2026.
  Existing Facebook collector bindings reference older devices, with expired
  authorization sessions. Last real collection failed root enumeration.
- Mercari live browser taxonomy discovery is disabled in current application
  code. This release does not claim to implement or verify a Mercari collector.
  Live category trees and field schemas cannot be declared complete from mocks
  or reference category imports.

## Release and rollback

Use the canonical backend runtime builder, migration preflight/promotion, then
serialized activation. The checksum-verified unchanged frontend/extension
artifacts are reused. Activation retains the previous known-good release and
rolls back on health failure. No destructive migration or storage change.

To start one batch after activation, enqueue the existing Celery task with
`args=[1, False, True]`. Inspect its returned job/session IDs, actual saved page
observations and AI reservations. Queued work or a healthy endpoint alone does
not prove successful product identification or external marketplace collection.
