from django.db import migrations

POSTGRES_VALID_URL = "url ~* '^https?://[^[:space:]/?#]+' AND url !~ '[[:space:]]'"
SQLITE_VALID_URL = r"url REGEXP '(?i)^https?://[^\s/?#]+' AND url NOT REGEXP '\s'"


def install_guards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        valid_url = POSTGRES_VALID_URL
    elif vendor == "sqlite":
        valid_url = SQLITE_VALID_URL
    else:
        raise RuntimeError(f"Signal source integrity is not supported on {vendor}.")

    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM signals_companysignal s "
            "JOIN discovery_sourcerecord r ON r.id = s.source_record_id "
            "WHERE (r.company_id IS NOT NULL AND r.company_id <> s.company_id) "
            f"OR NOT ({valid_url}) LIMIT 1"
        )
        if cursor.fetchone():
            raise RuntimeError(
                "Existing signals have invalid source records; correct them first."
            )

        if vendor == "postgresql":
            cursor.execute(
                f"""
                CREATE FUNCTION hivelab_signal_source_guard() RETURNS trigger AS $$
                BEGIN
                    PERFORM 1 FROM discovery_sourcerecord
                    WHERE id = NEW.source_record_id
                        AND (company_id IS NULL OR company_id = NEW.company_id)
                        AND {valid_url}
                    FOR UPDATE;
                    IF NOT FOUND THEN
                        RAISE EXCEPTION 'Invalid signal source'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
            cursor.execute(
                """
                CREATE TRIGGER signal_source_guard
                BEFORE INSERT OR UPDATE OF source_record_id, company_id
                ON signals_companysignal FOR EACH ROW
                EXECUTE FUNCTION hivelab_signal_source_guard()
                """
            )
            cursor.execute(
                f"""
                CREATE FUNCTION hivelab_source_update_guard() RETURNS trigger AS $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM signals_companysignal s
                        WHERE s.source_record_id = NEW.id
                            AND (
                                (NEW.company_id IS NOT NULL
                                    AND NEW.company_id <> s.company_id)
                                OR NOT ({valid_url.replace("url", "NEW.url")})
                            )
                    ) THEN
                        RAISE EXCEPTION 'Source update would invalidate a signal'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
            cursor.execute(
                """
                CREATE TRIGGER source_update_guard
                BEFORE UPDATE OF company_id, url ON discovery_sourcerecord
                FOR EACH ROW EXECUTE FUNCTION hivelab_source_update_guard()
                """
            )
        else:
            source_valid_url = valid_url.replace("url", "r.url")
            new_valid_url = valid_url.replace("url", "NEW.url")
            for operation in ("INSERT", "UPDATE OF source_record_id, company_id"):
                name = (
                    "signal_source_insert_guard"
                    if operation == "INSERT"
                    else "signal_source_update_guard"
                )
                cursor.execute(
                    f"""
                    CREATE TRIGGER {name} BEFORE {operation} ON signals_companysignal
                    FOR EACH ROW BEGIN
                        SELECT RAISE(ABORT, 'Invalid signal source')
                        WHERE NOT EXISTS (
                            SELECT 1 FROM discovery_sourcerecord r
                            WHERE r.id = NEW.source_record_id
                                AND (r.company_id IS NULL
                                    OR r.company_id = NEW.company_id)
                                AND {source_valid_url}
                        );
                    END
                    """
                )
            cursor.execute(
                f"""
                CREATE TRIGGER source_update_guard
                BEFORE UPDATE OF company_id, url ON discovery_sourcerecord
                FOR EACH ROW BEGIN
                    SELECT RAISE(ABORT, 'Source update would invalidate a signal')
                    WHERE EXISTS (
                        SELECT 1 FROM signals_companysignal s
                        WHERE s.source_record_id = NEW.id AND (
                            (NEW.company_id IS NOT NULL
                                AND NEW.company_id <> s.company_id)
                            OR NOT ({new_valid_url})
                        )
                    );
                END
                """
            )


def remove_guards(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        if schema_editor.connection.vendor == "postgresql":
            cursor.execute("DROP TRIGGER signal_source_guard ON signals_companysignal")
            cursor.execute("DROP TRIGGER source_update_guard ON discovery_sourcerecord")
            cursor.execute("DROP FUNCTION hivelab_signal_source_guard()")
            cursor.execute("DROP FUNCTION hivelab_source_update_guard()")
        elif schema_editor.connection.vendor == "sqlite":
            for name in (
                "signal_source_insert_guard",
                "signal_source_update_guard",
                "source_update_guard",
            ):
                cursor.execute(f"DROP TRIGGER {name}")
        else:
            raise RuntimeError(
                "Signal source integrity is not supported on this database."
            )


class Migration(migrations.Migration):
    dependencies = [
        ("discovery", "0001_initial"),
        ("signals", "0001_initial"),
    ]

    operations = [migrations.RunPython(install_guards, remove_guards)]
