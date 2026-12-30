import { useState, type ReactNode } from 'react';
import {
  Building2,
  Check,
  Copy,
  FileText,
  FolderKanban,
  Globe,
  Hash,
  LayoutTemplate,
  Layers,
  UserRound,
  Users,
} from 'lucide-react';
import type { EdgeStyle, NodeType, VerificationStatus } from '../api/types';
import { STATUS_LABELS } from '../lib/labels';

export type BadgeTone =
  | 'confirmed'
  | 'unverified'
  | 'hypothesis'
  | 'rejected'
  | 'demo'
  | 'muted'
  | 'accent';

export function Badge({
  tone = 'muted',
  children,
  title,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`badge badge--${tone}`} title={title}>
      {children}
    </span>
  );
}

const STATUS_TONE: Record<VerificationStatus, BadgeTone> = {
  confirmed: 'confirmed',
  unverified: 'unverified',
  hypothesis: 'hypothesis',
  rejected: 'rejected',
};

export function StatusBadge({ status }: { status: VerificationStatus | string }) {
  const tone = STATUS_TONE[status as VerificationStatus] ?? 'muted';
  return <Badge tone={tone}>{STATUS_LABELS[status as VerificationStatus] ?? status}</Badge>;
}

const TYPE_ICONS: Record<NodeType, typeof Globe> = {
  DOMAIN: Globe,
  WEBSITE: LayoutTemplate,
  PAGE: FileText,
  PROJECT: FolderKanban,
  ORGANIZATION: Building2,
  COMMUNITY: Users,
  TOPIC: Hash,
  PERSON: UserRound,
  CLUSTER: Layers,
};

export function TypeIcon({
  type,
  size = 15,
  className,
}: {
  type: NodeType | string;
  size?: number;
  className?: string;
}) {
  const Icon = TYPE_ICONS[type as NodeType] ?? Globe;
  return <Icon size={size} className={className} aria-hidden="true" />;
}

/** Real SVG stroke samples: the visual grammar lives in the legend and in the map. */
export function EdgeStroke({
  style,
  width = 42,
  className = '',
}: {
  style: EdgeStyle;
  width?: number;
  className?: string;
}) {
  const height = 12;
  const arrow = style !== 'structural';
  const lineEnd = arrow ? 32 : 40;
  const dash =
    style === 'structural'
      ? '0.1 3.4'
      : style === 'semantic'
        ? '6 4'
        : style === 'hypothesis'
          ? '2.6 3.6'
          : undefined;
  return (
    <svg
      className={`edge-stroke edge-stroke--${style} ${className}`}
      width={width}
      height={height}
      viewBox="0 0 44 12"
      fill="none"
      aria-hidden="true"
      focusable="false"
    >
      <line
        x1="3"
        y1="6"
        x2={lineEnd}
        y2="6"
        stroke="currentColor"
        strokeWidth={style === 'link' ? 2.1 : 1.7}
        strokeLinecap={style === 'structural' ? 'round' : 'butt'}
        strokeDasharray={dash}
      />
      {arrow && <path d="M31 2.2 L40.5 6 L31 9.8 Z" fill="currentColor" />}
    </svg>
  );
}

export function MetaRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="meta-row">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** Small clipboard button with a polite screen-reader confirmation. */
export function CopyButton({
  text,
  label = 'Скопировать URL',
  className = 'iconbtn iconbtn--xs',
}: {
  text: string;
  label?: string;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <>
      <button
        type="button"
        className={className}
        title={copied ? 'Скопировано' : label}
        aria-label={label}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1600);
          } catch {
            // Clipboard can be unavailable (insecure context or permissions): nothing is lost.
          }
        }}
      >
        {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
      </button>
      <span className="sr-only" role="status">
        {copied ? 'Скопировано в буфер обмена' : ''}
      </span>
    </>
  );
}
