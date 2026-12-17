DROP TABLE IF EXISTS user;

CREATE TABLE user (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role VARCHAR NOT NULL,
  registered VARCHAR NOT NULL,
  last_login VARCHAR,
  apitoken VARCHAR,
  theme VARCHAR,
  -- moved on by every logout, which ends every session issued before it; see
  -- authentication.password_mark
  session_generation INTEGER NOT NULL DEFAULT 0,
  -- sha256 of the admin's management token and when it expires (NULL: never); issue #345
  management_token_hash VARCHAR,
  management_token_expires VARCHAR
);
