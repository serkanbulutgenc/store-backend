# Integration credentials are stored encrypted in the database

The Owner connects services from the Dashboard, so credentials live in the database, encrypted with a key kept in an env file, separate from the Django secret key, and are never returned to the client. Rejected: env files (the Owner cannot connect without server access) and plain text (a copied database exposes the Owner's accounts). Cost: the key is not in the database, so a backup must also hold the env files, or the credentials are entered again after a rebuild.
