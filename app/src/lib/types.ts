import { tr } from "../i18n";
export type ItemType = "photo" | "book" | "map" | "document" | "pdf" | "object";
export type Profile = "photo" | "book" | "map" | "document";

export interface FileRec {
  id: string;
  role: "page" | "source" | "pdf" | "text" | "hocr" | "thumb" | "model" | "model-part" | "preview";
  seq: number | null;
  path: string;
  display_path?: string; // what to show: the capture-time crop (only the book), else a JPEG copy for HEIC/TIFF originals
  full_path?: string; // the whole frame (crop and redact editors draw on it)
  rel_path: string;
  mime: string | null;
  bytes: number;
  width: number | null;
  height: number | null;
  sha256: string;
  ocr_text: string | null;
  ocr_conf: number | null;
  extra: Record<string, any>;
}

export interface Version {
  id: string;
  number: number;
  kind: "original" | "enhanced" | "edited" | "reconstructed" | "ai-restored";
  label: string;
  parent_version_id: string | null;
  params: Record<string, any>;
  created_at: string;
  locked: boolean;
  pages: FileRec[];
  derivatives: FileRec[];
}

export interface Metadata {
  title_romanized?: string;
  creator_romanized?: string[];
  rights_uri?: string;
  genre?: string[];
  ark?: string;
  access_level?: "open" | "restricted" | "closed";
  access_until?: string;
  access_reason?: string;
  title?: string;
  alternative?: string;
  creator?: string[];
  contributor?: string[];
  subject?: string[];
  description?: string;
  publisher?: string;
  date?: string;
  type?: string;
  format?: string;
  identifier?: string;
  source?: string;
  language?: string[];
  relation?: string;
  coverage?: string;
  rights?: string;
  collection?: string;
  physical_location?: string;
  extent?: string;
  condition?: string;
  notes?: string;
  scale?: string;
  call_number?: string;
  dimensions?: string;
  material?: string;
  technique?: string;
  object_number?: string;
}

export interface Item {
  id: string;
  accession: string;
  type: ItemType;
  title: string | null;
  collection: string | null;
  status: string;
  metadata: Metadata;
  missing: string[];
  created_at: string;
  updated_at: string;
  versions: Version[];
}

export interface ItemSummary extends Omit<Item, "versions"> {
  latest_version: number;
  page_count: number;
  has_pdf: boolean;
  cover_path: string | null;
}

export interface EngineEvent {
  event: "ready" | "progress" | "phone.capture" | "phone.preview" | "phone.seen" | "engine.exit" | "job.update"
    | "agent.capture" | "hub.connected" | "hub.disconnected" | "hub.gap" | "hub.capture_pending" | "hub.capture_sent" | "hub.provisional_synced"
    | "authority.sync" | "lease.update" | "licence.update" | "ai.batch" | "stats.monthly_report";
  data: any;
}

export interface PhoneSession {
  live_url?: string | null;
  live_error?: string | null;
  live_qr_svg?: string;
  ca_url?: string;
  ca_qr_svg?: string;
  ca_sha256?: string;
  https_port?: number;
  token: string;
  url: string;
  ip: string;
  port: number;
  item_id: string | null;
  captures: number;
  qr_svg: string;
}

export const TYPE_LABEL: Record<ItemType, string> = {
  photo: tr("Photo"),
  book: tr("Book"),
  map: tr("Map"),
  document: tr("Document"),
  pdf: "PDF",
  object: tr("3D object"),
};
