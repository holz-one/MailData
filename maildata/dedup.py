import duckdb
from maildata.db import get_db


def deduplicate_database() -> dict:
    """
    Deduplicates the DuckDB emails table by sender, subject, and date.
    Preserves the best canonical record (prioritizing INBOX and Archive over All Mail, Junk, Trash).
    Safely cleans up duplicate IDs and any associated embeddings.
    """
    con = get_db(read_only=False)
    try:
        total_before = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]

        # Identify duplicate IDs beyond row_num 1
        con.execute("""
            CREATE TEMP TABLE duplicate_ids AS
            SELECT id FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY sender, subject, date 
                           ORDER BY 
                               CASE 
                                   WHEN mbox_source ILIKE '%inbox%' THEN 1
                                   WHEN mbox_source ILIKE '%archive%' THEN 2
                                   WHEN mbox_source ILIKE '%important%' THEN 3
                                   WHEN mbox_source ILIKE '%all mail%' THEN 4
                                   WHEN mbox_source ILIKE '%junk%' THEN 5
                                   WHEN mbox_source ILIKE '%trash%' THEN 6
                                   ELSE 7
                               END,
                               id ASC
                       ) as row_num
                FROM emails
            ) WHERE row_num > 1;
        """)

        dupe_count = con.execute("SELECT COUNT(*) FROM duplicate_ids;").fetchone()[0]
        if dupe_count > 0:
            con.execute("DELETE FROM email_embeddings WHERE email_id IN (SELECT id FROM duplicate_ids);")
            con.execute("DELETE FROM emails WHERE id IN (SELECT id FROM duplicate_ids);")

        con.execute("DROP TABLE IF EXISTS duplicate_ids;")

        total_after = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]
        duplicates_removed = total_before - total_after

        return {
            "success": True,
            "total_before": total_before,
            "total_after": total_after,
            "duplicates_removed": duplicates_removed,
            "message": f"Successfully removed {duplicates_removed:,} duplicate emails. Database now holds {total_after:,} unique messages."
        }
    except Exception as e:
        return {"success": False, "message": f"Deduplication failed: {str(e)}"}
    finally:
        con.close()
