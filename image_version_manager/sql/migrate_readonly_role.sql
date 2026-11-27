-- 为已有图片版本管理账号表增加只读角色。
-- 由数据库管理员在目标库执行一次；不会修改现有账号的角色或状态。
BEGIN;

ALTER TABLE public.image_manager_users
    DROP CONSTRAINT IF EXISTS image_manager_users_role_check;

ALTER TABLE public.image_manager_users
    ADD CONSTRAINT image_manager_users_role_check
    CHECK (role IN ('admin', 'user', 'readonly'));

COMMIT;
