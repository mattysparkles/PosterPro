ALTER TABLE vine_image_recovery_jobs
    ALTER COLUMN asin DROP NOT NULL;

-- A user can own multiple physical/listing records for the same ASIN. The
-- old user+ASIN constraint allowed only one job row and could leave later
-- listings without a recoverable listing_id association.
ALTER TABLE vine_image_recovery_jobs
    DROP CONSTRAINT IF EXISTS uq_vine_image_recovery_user_asin;

CREATE UNIQUE INDEX IF NOT EXISTS uq_vine_image_recovery_user_asin_listing
    ON vine_image_recovery_jobs(user_id, asin, listing_id)
    WHERE asin IS NOT NULL AND listing_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_vine_image_recovery_user_asin_unlinked
    ON vine_image_recovery_jobs(user_id, asin)
    WHERE asin IS NOT NULL AND listing_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_vine_image_recovery_user_listing_without_asin
    ON vine_image_recovery_jobs (user_id, listing_id)
    WHERE asin IS NULL AND listing_id IS NOT NULL;
