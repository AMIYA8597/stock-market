"use client";

import { useEffect, useState } from 'react';
import { Link } from '@/i18n/navigation';
import { Calendar, Tag } from 'lucide-react';
import { Card, CardContent, Badge, PaginationControls } from "@neuroquant/ui";
import { blogApi } from '@/lib/api-client';

interface BlogCardPost {
  slug: string;
  title: string;
  excerpt: string;
  date: string;
  tags: string[];
}

const seedPosts: BlogCardPost[] = [];

function toBlogDateLabel(value: string | null | undefined): string {
  if (!value) {
    return 'Draft';
  }

  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return 'Draft';
  }

  return parsed.toLocaleDateString('en-US', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}

export function BlogIndexPage(): JSX.Element {
  const [posts, setPosts] = useState<BlogCardPost[]>(seedPosts);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [hasNextPage, setHasNextPage] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let mounted = true;
    setLoading(true);
    const offset = (page - 1) * pageSize;

    // Fetch one extra item to detect whether another page exists.
    blogApi
      .listPosts(pageSize + 1, offset)
      .then((response) => {
        if (!mounted) {
          return;
        }

        setHasNextPage(response.items.length > pageSize);
        setPosts(
          response.items.slice(0, pageSize).map((item) => ({
            slug: item.slug || 'untitled-post',
            title: item.title || 'Untitled post',
            excerpt: item.excerpt || 'No summary available yet.',
            date: toBlogDateLabel(item.published_at),
            tags: ['Research'],
          }))
        );
      })
      .catch(() => {
        if (!mounted) {
          return;
        }
      })
      .finally(() => {
        if (mounted) {
          setLoading(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, [page, pageSize]);

  return (
    <section className="mx-auto grid max-w-7xl gap-6 px-4 py-10 sm:px-6 lg:grid-cols-[1.7fr_0.8fr] lg:px-8">
      <div className="space-y-4">
        <h1 className="text-[var(--ds-heading-2)] font-semibold">Research Journal</h1>
        {posts.map((post) => (
          <Card key={post.slug} className="bg-[var(--ds-surface-1)]/90">
            <CardContent className="p-5">
              <Link href={`/blog/${post.slug}`} className="text-lg font-semibold leading-tight transition hover:text-[var(--ds-color-primary-300)]">
                {post.title}
              </Link>
              <p className="mt-2 text-sm text-[var(--ds-text-secondary)]">{post.excerpt}</p>
              <div className="mt-3 flex items-center gap-3 text-xs text-[var(--ds-text-muted)]">
                <span className="inline-flex items-center gap-1">
                  <Calendar className="h-3.5 w-3.5" />
                  {post.date}
                </span>
                <span className="inline-flex items-center gap-1">
                  <Tag className="h-3.5 w-3.5" />
                  {post.tags.join(' | ')}
                </span>
              </div>
            </CardContent>
          </Card>
        ))}
        <PaginationControls
          page={page}
          pageSize={pageSize}
          currentItemCount={posts.length}
          hasNextPage={hasNextPage}
          isLoading={loading}
          itemLabel="articles"
          onPageChange={setPage}
          onPageSizeChange={(nextSize) => {
            setPageSize(nextSize);
            setPage(1);
          }}
          className="rounded-lg border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)]/90"
        />
      </div>
      <aside className="space-y-4">
        <Card className="bg-[var(--ds-surface-1)]/90">
          <CardContent className="p-5">
            <p className="text-xs uppercase tracking-[0.1em] text-[var(--ds-text-muted)]">Categories</p>
            <div className="mt-3 flex flex-wrap gap-2">
              {['AI Models', 'Risk', 'Signals', 'Portfolio', 'MLOps'].map((tag) => (
                <Badge key={tag} variant="outline">
                  {tag}
                </Badge>
              ))}
            </div>
          </CardContent>
        </Card>
      </aside>
    </section>
  );
}

export function BlogArticlePage({ slug }: { slug: string }): JSX.Element {
  const [title, setTitle] = useState<string | null>(null);
  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);

  useEffect(() => {
    let mounted = true;
    setLoading(true);
    setNotFound(false);

    blogApi
      .getPost(slug)
      .then((post) => {
        if (!mounted) {
          return;
        }
        setTitle(post.title);
        setContent(post.content);
      })
      .catch(() => {
        if (!mounted) {
          return;
        }
        setNotFound(true);
      })
      .finally(() => {
        if (mounted) {
          setLoading(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, [slug]);

  if (loading) {
    return (
      <article className="mx-auto max-w-3xl px-4 py-12 sm:px-6">
        <p className="text-sm text-[var(--ds-text-muted)]">Loading article...</p>
      </article>
    );
  }

  if (notFound || !title) {
    return (
      <article className="mx-auto max-w-3xl px-4 py-12 sm:px-6 space-y-3">
        <h1 className="text-[var(--ds-heading-2)] font-semibold">Article not found</h1>
        <p className="text-base leading-7 text-[var(--ds-text-secondary)]">
          No published post exists for slug &ldquo;{slug}&rdquo;.
        </p>
        <Link href="/blog" className="inline-block text-sm text-[var(--ds-color-primary-300)] hover:underline">
          Back to Research Journal
        </Link>
      </article>
    );
  }

  return (
    <article className="mx-auto max-w-3xl px-4 py-12 sm:px-6">
      <h1 className="text-[var(--ds-heading-2)] font-semibold">{title}</h1>
      <p className="mt-4 text-base leading-7 text-[var(--ds-text-secondary)]">{content}</p>
    </article>
  );
}
