-- Owner-selected catalog identities are optional soft ranking preferences.
ALTER TABLE customer_preferences_v1 ADD COLUMN favorite_dish_ids TEXT NOT NULL DEFAULT '[]';
