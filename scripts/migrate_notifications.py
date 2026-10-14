import asyncio
from postgresql_db.database import get_pool, create_pool

async def migrate():
    await create_pool()
    pool = get_pool()
    async with pool.acquire() as conn:
        print("Migrating notifications schema...")
        await conn.execute("""
            ALTER TABLE notifications ADD COLUMN IF NOT EXISTS sender_name VARCHAR(255);
            ALTER TABLE notifications ADD COLUMN IF NOT EXISTS sender_avatar VARCHAR(500);
            ALTER TABLE notifications ADD COLUMN IF NOT EXISTS attachments JSONB;
            ALTER TABLE notifications ALTER COLUMN user_id TYPE VARCHAR(255) USING user_id::text;
        """)
        print("Notifications migration completed successfully!")

if __name__ == "__main__":
    asyncio.run(migrate())
