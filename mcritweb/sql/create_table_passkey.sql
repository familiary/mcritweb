DROP TABLE IF EXISTS passkey;

-- One row per passkey a user has added, as another way to sign in to their account; the
-- password stays. `credential_id` is the authenticator's id for the credential, in
-- base64url, and is what a sign-in looks the row up by. `public_key` is the COSE key the
-- sign-in signatures are checked against, and `sign_count` the counter the authenticator
-- last reported. `added` is written like the user timestamps (db.format_timestamp).
-- Neither the id nor the key has a size: an ES256 key is under 100 bytes, but a
-- post-quantum one such as ML-DSA takes several KB, so both are TEXT/BLOB, never VARCHAR(n).
-- `transports` is the JSON list the browser reported the passkey reachable over, such as
-- ["hybrid", "internal"] ("hybrid" is a phone, through a QR code), and empty if it said none.
CREATE TABLE passkey (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  credential_id TEXT UNIQUE NOT NULL,
  public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL DEFAULT 0,
  name VARCHAR NOT NULL,
  added VARCHAR NOT NULL,
  transports TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX idx_passkey_user ON passkey (user_id);
