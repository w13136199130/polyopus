-- O-20: image dimensions + display derivative metadata for attachments.
ALTER TABLE attachments ADD COLUMN width INTEGER;
ALTER TABLE attachments ADD COLUMN height INTEGER;
ALTER TABLE attachments ADD COLUMN resized INTEGER NOT NULL DEFAULT 0;
ALTER TABLE attachments ADD COLUMN display_storage_key TEXT;
ALTER TABLE attachments ADD COLUMN display_mime TEXT;
ALTER TABLE attachments ADD COLUMN display_size INTEGER;
