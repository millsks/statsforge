# Object storage

A library can be a folder of Parquet files in S3-compatible storage, such as NetApp StorageGRID. It works like a database library:

```python
from statsforge_sas import lib

lake = lib("lake")
list(lake)
lake["alerts"].read(columns=["id", "amount"], where=[("region", "=", "EAST")])
lake["results"].save(frame)  # fails if the table exists
lake["results"].save(frame, mode="replace")
```

Only the columns and rows you ask for reach your session.

## Set it up

```toml
[object_storage]
endpoint = "https://storagegrid.example.com:10443"
region = "us-east-1"  # the default; use your grid's region if it has another
ca_file = "company-ca.pem"  # only if your company signs its own certificates

[organizations.retail-banking.teams.fraud-analytics]
libraries.lake = { kind = "s3", bucket = "analytics", prefix = "fraud" }
libraries.shared = { kind = "s3", bucket = "analytics", prefix = "shared", access = "read" }
```

Put the storage account's keys in the files `object-storage-access-key` and `object-storage-secret-key`, in the data gateway's folder. See [Secrets](secrets.md). Never put them in `statsforge.toml`.

Leave out `prefix` if a bucket belongs to one team. Statsforge won't start if one library's folder is inside another's, because its team would see the other's data.

The bucket has to exist already. When the data gateway starts, it logs an error for each library it can't list.

## Who can do what

Claims decide, as with the [database](database.md#who-can-do-what). Readers read, and members also save, unless the library has `access = "read"`. The data gateway checks each request, and records each read and save in the audit log.

Sessions never see a storage key. It would open every team's folder.

## What counts as a table

- **A file** called `alerts.parquet` is the table `alerts`.
- **A folder** of Parquet files is one table, as Spark writes it. Folders such as `region=EAST` become a column. Such a table can only be read.
- Other files, and names that start with `_` or `.`, are left out.

You can't add rows to a saved table, because S3 files can't be changed. Save the new rows under another name, or replace the table.

[Totals](database.md#totals) and [data rules](data-rules.md) only cover database tables for now. For totals, read the columns you need and use DuckDB or pandas.

## NetApp StorageGRID

- **Permissions.** Create a user in the tenant account that owns the bucket. Its group needs `s3:ListBucket` on the bucket, `s3:GetObject` and `s3:PutObject` on the files, and `s3:AbortMultipartUpload` for large saves. It doesn't need to delete files or manage buckets.
- **Consistency.** By default, a [replaced file can look old for a moment](https://docs.netapp.com/us-en/storagegrid/s3/consistency.html). If that matters, ask for **Strong-site** consistency on the bucket.
- **Several tenants.** A key belongs to one tenant, and Statsforge uses one key. A bucket in another tenant needs a bucket policy that lets this user in.
- **Older versions.** Statsforge sends ordinary signed S3 requests, without the newer checksum formats. It has been tested with a small S3 server, but not yet on StorageGRID itself.

## Saving at the same time

If two people create the same table at the same moment through Statsforge, the first save wins and the other person gets a message. That doesn't cover programs that write to the bucket directly.
