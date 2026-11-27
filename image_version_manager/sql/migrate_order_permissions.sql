BEGIN;
ALTER TABLE public.image_manager_users ADD COLUMN IF NOT EXISTS permissions jsonb NOT NULL DEFAULT '[]'::jsonb;
COMMIT;
-- 应用数据库账号另需：订单表 SELECT、INSERT、序列 USAGE；画稿表 SELECT。
