-- ============================================================
--  Inscription libre aux envois de citations
--  À coller UNE FOIS dans Supabase : menu « SQL Editor » > « New query » > coller tout > « Run ».
--  Peut être relancé sans risque. Aucune donnée existante n'est modifiée.
-- ============================================================
begin;

-- La case « Ouvert aux inscriptions » de chaque envoi (décochée par défaut)
alter table public.envois add column if not exists ouvert boolean not null default false;

-- Demandes en attente de confirmation par e-mail. Aucun accès direct : tout passe par les fonctions ci-dessous.
create table if not exists public.envoi_inscriptions (
  id          bigint generated always as identity primary key,
  envoi_id    bigint not null references public.envois(id) on delete cascade,
  nom         text not null default '',
  email       text not null,
  jeton       uuid not null unique default gen_random_uuid(),
  demande_le  timestamptz not null default now(),
  envoye_le   timestamptz,     -- e-mail de confirmation parti
  confirme_le timestamptz,
  unique (envoi_id, email)
);
alter table public.envoi_inscriptions enable row level security;
revoke all on public.envoi_inscriptions from public, anon, authenticated;

-- Un envoi accepte-t-il des inscriptions en ce moment ?
create or replace function public.envoi_ouvert(e public.envois) returns boolean
language sql stable set search_path = public as $$
  select e.ouvert and e.actif and (e.fin is null or e.fin::date >= (now() at time zone 'Europe/Paris')::date)
$$;
revoke all on function public.envoi_ouvert(public.envois) from public, anon, authenticated;

-- Page publique : les envois ouverts (nom et rythme seulement)
create or replace function public.envois_ouverts() returns jsonb
language sql stable security definer set search_path = public as $$
  select coalesce(jsonb_agg(jsonb_build_object('id', e.id, 'nom', e.nom, 'freq', e.freq, 'jours', e.jours,
           'jour_mois', e.jour_mois, 'heure', e.heure, 'nb', e.nb) order by e.id), '[]'::jsonb)
  from envois e where envoi_ouvert(e)
$$;

-- Page publique : demander une inscription.
-- La réponse est la même que l'adresse soit déjà inscrite ou non, pour ne rien révéler.
create or replace function public.demander_inscription(p_envoi bigint, p_nom text, p_email text) returns void
language plpgsql security definer set search_path = public as $$
declare
  v_email text := lower(trim(coalesce(p_email, '')));
  -- ni retour à la ligne, ni signes qui gêneraient l'en-tête de l'e-mail ou la liste des destinataires
  v_nom text := left(trim(regexp_replace(coalesce(p_nom, ''), '[[:cntrl:]<>",;@]+', ' ', 'g')), 80);
  d envoi_inscriptions;
begin
  if length(v_email) > 200 or v_email !~ '^[a-z0-9._%+''-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$' then
    raise exception 'adresse_invalide';
  end if;
  if not exists (select 1 from envois e where e.id = p_envoi and envoi_ouvert(e)) then
    raise exception 'envoi_ferme';
  end if;
  perform pg_advisory_xact_lock(hashtext('demander_inscription'));
  delete from envoi_inscriptions where demande_le < now() - interval '30 days';
  if exists (select 1 from envoi_destinataires x where x.envoi_id = p_envoi and lower(x.email) = v_email and x.actif) then
    return;
  end if;
  select * into d from envoi_inscriptions i where i.envoi_id = p_envoi and i.email = v_email;
  if found and d.confirme_le is null and d.demande_le > now() - interval '1 day' then
    return;   -- déjà demandé aujourd'hui : pas de second e-mail
  end if;
  -- garde-fous contre les abus : 3 demandes par adresse et 100 en tout par 24 heures
  if (select count(*) from envoi_inscriptions i where i.email = v_email and i.demande_le > now() - interval '1 day') >= 3
     or (select count(*) from envoi_inscriptions i where i.demande_le > now() - interval '1 day') >= 100 then
    raise exception 'trop_de_demandes';
  end if;
  insert into envoi_inscriptions (envoi_id, nom, email) values (p_envoi, v_nom, v_email)
  on conflict (envoi_id, email) do update
    set nom = excluded.nom, jeton = gen_random_uuid(), demande_le = now(), envoye_le = null, confirme_le = null;
end $$;

-- Lien reçu par e-mail : valable 7 jours. Rend le nom de l'envoi, ou rien si le lien n'est plus valable.
create or replace function public.confirmer_inscription(p_jeton uuid) returns text
language plpgsql security definer set search_path = public as $$
declare
  d envoi_inscriptions;
  v_nom text;
begin
  select * into d from envoi_inscriptions i where i.jeton = p_jeton for update;
  if not found then return null; end if;
  select e.nom into v_nom from envois e where e.id = d.envoi_id and (d.confirme_le is not null or envoi_ouvert(e));
  if v_nom is null then return null; end if;
  if d.confirme_le is not null then return v_nom; end if;   -- second clic : rien à refaire
  if d.envoye_le is null or d.envoye_le < now() - interval '7 days' then return null; end if;
  update envoi_destinataires x set actif = true, desinscrit_le = null
    where x.envoi_id = d.envoi_id and lower(x.email) = d.email;
  if not found then
    insert into envoi_destinataires (envoi_id, nom, email, actif) values (d.envoi_id, d.nom, d.email, true);
  end if;
  update envoi_inscriptions set confirme_le = now() where id = d.id;
  return v_nom;
end $$;

-- Pour l'automate d'envoi seulement. La clé est vérifiée par la fonction existante envois_donnees.
create or replace function public.verifier_cle_envois(p_cle text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if to_jsonb(envois_donnees(p_cle)) -> 'envois' is null then raise exception 'cle_refusee'; end if;
end $$;
revoke all on function public.verifier_cle_envois(text) from public, anon, authenticated;

create or replace function public.inscriptions_a_confirmer(p_cle text) returns jsonb
language plpgsql security definer set search_path = public as $$
begin
  if not exists (select 1 from envoi_inscriptions where envoye_le is null) then return '[]'::jsonb; end if;
  perform verifier_cle_envois(p_cle);
  return (select coalesce(jsonb_agg(jsonb_build_object('id', i.id, 'email', i.email, 'jeton', i.jeton, 'envoi', e.nom) order by i.id), '[]'::jsonb)
          from envoi_inscriptions i join envois e on e.id = i.envoi_id where i.envoye_le is null and envoi_ouvert(e));
end $$;

create or replace function public.inscriptions_noter(p_cle text, p_ids bigint[]) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform verifier_cle_envois(p_cle);
  update envoi_inscriptions set envoye_le = now() where id = any(p_ids) and envoye_le is null;
end $$;

revoke all on function public.envois_ouverts(), public.demander_inscription(bigint, text, text),
  public.confirmer_inscription(uuid), public.inscriptions_a_confirmer(text), public.inscriptions_noter(text, bigint[]) from public;
grant execute on function public.envois_ouverts(), public.demander_inscription(bigint, text, text),
  public.confirmer_inscription(uuid), public.inscriptions_a_confirmer(text), public.inscriptions_noter(text, bigint[]) to anon, authenticated;

commit;
notify pgrst, 'reload schema';
