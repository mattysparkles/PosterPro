-- Keep on-site public catalog visibility independent from any marketplace state.
-- The default is false so existing draft/review rows remain hidden until
-- explicitly selected for the owner's store catalog.
ALTER TABLE listings
    ADD COLUMN IF NOT EXISTS storefront_catalog_visible BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS ix_listings_storefront_catalog_visible
    ON listings (storefront_catalog_visible);
