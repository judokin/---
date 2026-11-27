-- 在 luyao 数据库中，由数据库管理员执行。
-- 先执行 create_listing_image_versions.sql。
-- 仅新增版本表读写、序列使用和会话行锁所需的最小列级权限。
BEGIN;
GRANT USAGE ON SCHEMA public TO rpa;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.listing_image_versions TO rpa;
GRANT USAGE, SELECT ON SEQUENCE public.listing_image_versions_id_seq TO rpa;
-- PostgreSQL FOR SHARE/FOR UPDATE 要求至少一列的 UPDATE 权限。
-- 保存事务锁住会话以与退出/冻结协调；业务代码不会修改会话过期时间。
GRANT UPDATE (expires_at) ON public.image_manager_sessions TO rpa;
COMMIT;
