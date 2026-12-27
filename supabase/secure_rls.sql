-- ============================================================================
-- Supabase jadvallarini ochiq (anon) kirishdan yopish.
--
-- !!! FAQAT quyidagilar bajarilgandan KEYIN ishga tushiring !!!
--   1. Render'da SUPABASE_SERVICE_KEY o'rnatilgan (Supabase → Project Settings → API Keys → secret key).
--   2. Botga /status yozganda: "Service key: bor" va "WebApp API: yoqilgan" chiqadi.
--   3. Telegram'da ilovani bot tugmasi orqali ochib, belgi qo'yib ko'rdingiz — "Saqlandi" chiqdi.
--
-- Bu skript hech qanday ma'lumotni O'CHIRMAYDI — faqat kim o'qiy/yoza olishini cheklaydi.
-- Keyin faqat bot (service key) kira oladi; webapp ma'lumotni bot API orqali saqlaydi.
-- Eslatma: Telegram'dan tashqarida (oddiy brauzerda) ochilgan sahifa endi bulutga saqlay olmaydi,
-- uning ma'lumoti faqat o'sha brauzerda qoladi.
-- ============================================================================

begin;

alter table public.habit_progress enable row level security;
alter table public.bot_users enable row level security;

-- Eski ochiq policy'larni olib tashlaymiz (service_role RLS'ni baribir chetlab o'tadi)
do $$
declare p record;
begin
  for p in
    select policyname, tablename from pg_policies
    where schemaname = 'public' and tablename in ('habit_progress', 'bot_users')
  loop
    execute format('drop policy %I on public.%I', p.policyname, p.tablename);
  end loop;
end $$;

revoke all on public.habit_progress from anon, authenticated;
revoke all on public.bot_users from anon, authenticated;

-- Baza hajmi funksiyasi faqat bot uchun
do $$
begin
  if exists (select 1 from pg_proc where proname = 'get_db_size_mb' and pronamespace = 'public'::regnamespace) then
    execute 'revoke execute on function public.get_db_size_mb() from anon, authenticated, public';
  end if;
end $$;

commit;

-- ============================================================================
-- ORQAGA QAYTARISH (agar biror narsa ishlamasa — ma'lumotga ta'sir qilmaydi):
--
-- begin;
-- grant select, insert, update on public.habit_progress to anon;
-- grant select, insert, update on public.bot_users to anon;
-- create policy "anon_all_habit_progress" on public.habit_progress for all to anon using (true) with check (true);
-- create policy "anon_all_bot_users" on public.bot_users for all to anon using (true) with check (true);
-- grant execute on function public.get_db_size_mb() to anon;
-- commit;
-- ============================================================================
