-- Keep the comment-reply audit states aligned with YouTube moderation outcomes.
-- Held/spam replies must remain visible for owner attention and must not allow
-- a second reply draft for the same top-level comment.

alter table public.comment_reply_drafts
  drop constraint if exists comment_reply_drafts_status_check;

alter table public.comment_reply_drafts
  add constraint comment_reply_drafts_status_check
  check (status in (
    'pending_review',
    'approved',
    'publishing',
    'published',
    'failed',
    'verification_unavailable',
    'stale',
    'rejected',
    'held_for_review',
    'likely_spam'
  ));

drop index if exists public.comment_reply_drafts_one_active_per_parent_idx;

create unique index comment_reply_drafts_one_active_per_parent_idx
  on public.comment_reply_drafts (owner_key, parent_comment_id)
  where status in (
    'pending_review',
    'approved',
    'publishing',
    'verification_unavailable',
    'held_for_review',
    'likely_spam'
  );
