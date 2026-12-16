DROP TABLE IF EXISTS webauthn_challenge;

-- The passkey challenges handed out and not yet answered (#391). A browser gets one with
-- the options for navigator.credentials, and the answer has to sign it; the row is deleted
-- when the answer comes, in one statement that also checks `purpose` ("registration" or
-- "sign_in"), `user_id` (the account a registration was started for, NULL for a sign-in)
-- and `expires_at` (Unix seconds), so a challenge is used once even by a copy of the
-- session cookie that names it. Expired rows are pruned whenever a new one is added, and
-- `remote_addr`, the address it was handed to, bounds how many one address holds.
CREATE TABLE webauthn_challenge (
  challenge TEXT PRIMARY KEY,
  purpose TEXT NOT NULL,
  user_id INTEGER NULL,
  expires_at INTEGER NOT NULL,
  remote_addr TEXT NULL
);

CREATE INDEX idx_webauthn_challenge_expires ON webauthn_challenge (expires_at);
CREATE INDEX idx_webauthn_challenge_address ON webauthn_challenge (remote_addr);
