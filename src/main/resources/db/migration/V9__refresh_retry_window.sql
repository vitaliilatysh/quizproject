-- Lets a client whose refresh response was lost present the replaced token once
-- more. Both columns are nullable, so sessions rotated by an older version have
-- no window and keep treating a replaced token as a replay.
ALTER TABLE refresh_sessions
  ADD COLUMN previous_token_hash CHAR(64) NULL,
  ADD COLUMN previous_token_valid_until DATETIME(6) NULL;
