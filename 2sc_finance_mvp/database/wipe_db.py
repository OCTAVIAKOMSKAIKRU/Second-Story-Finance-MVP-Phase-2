import mysql.connector
import os
from dotenv import load_dotenv

load_dotenv()

def wipe_tables():
    """DESTRUCTIVE: drops the transactions and documents tables. Development databases only."""
    db = os.getenv("DB_NAME")
    if input(f"This permanently deletes ALL transactions and documents in '{db}'. Type the database name to continue: ").strip() != db:
        print("Cancelled. Nothing was changed.")
        return
    conn = mysql.connector.connect(
        host=os.getenv("DB_HOST"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASS"),
        database=os.getenv("DB_NAME")
    )
    cursor = conn.cursor()
    
    print("🛠️ Starting Database Wipe...")
    
    # Disable checks to avoid 'foreign key constraint' errors
    cursor.execute("SET FOREIGN_KEY_CHECKS = 0;")
    
    # Drop the tables causing the 'doc_id' conflict
    cursor.execute("DROP TABLE IF EXISTS transactions;")
    cursor.execute("DROP TABLE IF EXISTS documents;")
    
    cursor.execute("SET FOREIGN_KEY_CHECKS = 1;")
    conn.commit()
    
    print("✅ Success! Tables dropped. They are rebuilt the next time the app starts.")
    conn.close()

if __name__ == "__main__":
    wipe_tables()