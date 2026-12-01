"""The bounded input and database profile used by both transactional writers."""

FORMAT = """
CREATE TABLE catalog_meta(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  revision TEXT NOT NULL,
  archive_sha256 TEXT NOT NULL,
  member_sha256 TEXT NOT NULL
) STRICT;
CREATE TABLE stops(
  stop_id BLOB PRIMARY KEY CHECK(length(stop_id) BETWEEN 1 AND 256),
  name BLOB NOT NULL CHECK(length(name) <= 1024)
) STRICT, WITHOUT ROWID;
"""
MAX_DOCUMENT = 2 << 20
RECEIPT_SCHEMA = """
CREATE TABLE catalog_receipts(
  request_id TEXT PRIMARY KEY,
  expected_revision TEXT NOT NULL,
  applied_revision TEXT NOT NULL
) STRICT, WITHOUT ROWID;
"""
FIND_RECEIPT = """SELECT 1 FROM catalog_receipts
  WHERE request_id=?1 AND expected_revision=?2 AND applied_revision=?3"""
FIND_REQUEST = "SELECT 1 FROM catalog_receipts WHERE request_id=?1"
SAVE_RECEIPT = "INSERT INTO catalog_receipts VALUES(?1,?2,?3)"
VERIFY_DOCUMENT = """SELECT 1 WHERE CASE WHEN json_valid(?1) THEN
  json_type(?1)='object'
  AND json_type(?1,'$.stops')='array'
  AND json_array_length(?1,'$.stops') BETWEEN 1 AND 65000
  AND json_type(?1,'$.archive_sha256')='text'
  AND length(json_extract(?1,'$.archive_sha256'))=64
  AND length(CAST(json_extract(?1,'$.archive_sha256') AS BLOB))=64
  AND json_extract(?1,'$.archive_sha256') NOT GLOB '*[^0-9a-f]*'
  AND json_type(?1,'$.member_sha256')='text'
  AND length(json_extract(?1,'$.member_sha256'))=64
  AND length(CAST(json_extract(?1,'$.member_sha256') AS BLOB))=64
  AND json_extract(?1,'$.member_sha256') NOT GLOB '*[^0-9a-f]*'
  ELSE 0 END"""
VERIFY_GENERATION = "SELECT 1 FROM catalog_meta WHERE singleton=1 AND revision=?1"
REMOVE_OLD = "DELETE FROM stops"
INSERT_ROWS = """INSERT INTO stops SELECT
  CASE WHEN type='array' THEN CASE WHEN json_array_length(value)=2
    AND json_type(value,'$[0]')='text' THEN CAST(json_extract(value,'$[0]') AS BLOB) END END,
  CASE WHEN type='array' THEN CASE WHEN json_type(value,'$[1]')='text'
    THEN CAST(json_extract(value,'$[1]') AS BLOB) END END
  FROM json_each(?1,'$.stops')"""
UPDATE_GENERATION = """UPDATE catalog_meta SET revision=?1,
  archive_sha256=json_extract(?2,'$.archive_sha256'),
  member_sha256=json_extract(?2,'$.member_sha256') WHERE singleton=1"""
VERIFY_STAGED = """SELECT 1 FROM catalog_meta WHERE singleton=1 AND revision=?1
  AND archive_sha256=json_extract(?2,'$.archive_sha256')
  AND member_sha256=json_extract(?2,'$.member_sha256')
  AND (SELECT count(*) FROM stops)=json_array_length(?2,'$.stops')"""
HELP = "Usage: catalog-update DATABASE REQUEST_ID CURRENT_SHA256 NEW_SHA256 APPROVED_CATALOG\n"
