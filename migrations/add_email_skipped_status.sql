-- Add the terminal status used for non-CV Gmail messages.
-- Safe to run repeatedly; it does not modify existing rows.

alter type email_processing_status add value if not exists 'skipped';
