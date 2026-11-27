-- 本次升级执行一次；保留旧角色的图片访问能力及已有订单权限。
-- 管理员修改授权之后不要重复执行此回填脚本。
UPDATE public.image_manager_users
SET permissions = permissions || CASE WHEN role = 'readonly'
    THEN '["images.view"]'::jsonb
    ELSE '["images.view", "images.edit"]'::jsonb END,
    updated_at = NOW()
WHERE NOT (permissions ?| ARRAY['images.view', 'images.edit']);
