<?php

/**
 * EXAMPLE — how Lexi eLibrary binds its own catalogue. Adjust model/column names to the
 * eLibrary schema (this file was written without access to that repo).
 *
 * Showing a 3D object on the public eLibrary page (React):
 *   <model-viewer src={glbUrl} poster={isoPreviewUrl} camera-controls ar ar-modes="webxr scene-viewer quick-look"
 *                 alt={title} style={{width:'100%',height:480}} />
 *   `ar` gives "View in your space" on Android (Scene Viewer) and iPhone (Quick Look — model-viewer
 *   converts the GLB to USDZ in the browser), no extra file needed.
 *
 * Register in the eLibrary's AppServiceProvider or .env:
 *   SCAN_IMPORT_MAPPER=App\ScanImport\ElibraryMapper
 */

namespace App\ScanImport;

use App\Models\Resource;            // the eLibrary's book/document model (assumed)
use Illuminate\Support\Facades\DB;
use Lexicore\ScanImport\Contracts\CatalogMapper;
use Lexicore\ScanImport\Contracts\CatalogRef;
use Lexicore\ScanImport\Schema\ItemRecord;

final class ElibraryMapper implements CatalogMapper
{
    private const TYPE_MAP = ['book' => 'book', 'photo' => 'image', 'map' => 'map', 'document' => 'document', 'pdf' => 'document', 'object' => '3d-object'];

    public function find(string $accession): ?CatalogRef
    {
        $r = Resource::query()->where('identifier', $accession)->first(['id', 'import_fingerprint']);
        return $r ? new CatalogRef((string) $r->id, $r->import_fingerprint) : null;
    }

    public function upsert(ItemRecord $record, array $files, ?string $fullText, ?CatalogRef $existing, array $catalogRecords = []): string
    {
        return DB::transaction(function () use ($record, $files, $fullText, $catalogRecords) {
            $res = Resource::query()->updateOrCreate(['identifier' => $record->accession], [
                'type' => self::TYPE_MAP[$record->itemType],
                'title' => $record->title(),
                'title_alt' => $record->dc('alternative'),
                'authors' => $record->dc('creator') ?? [],
                'publisher' => $record->dc('publisher'),
                'published_year' => substr((string) $record->dc('date'), 0, 4) ?: null,
                'languages' => $record->languages(),
                'subjects' => $record->dc('subject') ?? [],
                'description' => $record->dc('description'),
                'rights' => $record->dc('rights'),
                'collection' => $record->local['collection'] ?? null,
                'physical_location' => $record->local['physical_location'] ?? null,
                'full_text' => $fullText,                // feeds the existing search / RAG indexer
                'source' => 'lexi-digital-scan',
                'import_fingerprint' => $record->fingerprint(),
                'status' => 'draft',                     // librarian publishes after review
                'ai_generated' => $record->isAiGenerated(), // show "AI-restored image" on the public page
                'marcxml' => $catalogRecords['marc21'] ?? null,   // e.g. offer "Download MARC" / sync to Koha
                'bibframe' => $catalogRecords['bibframe'] ?? null,
            ]);

            // Authors (v1.14): stations pull eLibrary admin's authors (GET /api/scan-import/authors) and send
            // their ids back, so ATTACH the existing authors; only names without an id may create (or match) one.
            // Adapt Author / author_resource to the real models.
            $ids = $record->elibraryAuthorIds('creator');
            $linked = array_column(array_filter($record->authorities(), fn ($a) => ($a['field'] ?? '') === 'creator' && !empty($a['elibrary_id'])), 'value');
            foreach ((array) ($record->dc('creator') ?? []) as $name) {
                if (!in_array($name, $linked, true)) {
                    $ids[] = (string) \App\Models\Author::query()->firstOrCreate(['name' => $name])->id;
                }
            }
            $res->authors()->sync(array_values(array_unique($ids)));   // keeps the station's order if the pivot has a position column

            // Main file: 3D model (GLB, show with <model-viewer>), else the searchable PDF, else the first image
            $main = $record->model() ?? $record->pdf() ?? ($record->filesByUse('access-image')[0] ?? null);
            if ($stats = $record->modelStats()) {
                $res->update(['model_extents_m' => $stats['extents'] ?? null, 'dimensions' => $record->local['dimensions'] ?? null]);
            }
            // cover thumbnail for 3D: the iso preview render
            foreach ($record->filesByUse('preview') as $p) {
                if (str_ends_with($p->href, 'iso.png')) {
                    $res->update(['cover_path' => $files[$p->href]]);
                }
            }
            if ($main) {
                $res->update(['file_path' => $files[$main->href], 'file_sha256' => $main->sha256]);
            }
            // Page images as attachments, in order
            $res->attachments()->where('role', 'page')->delete();
            foreach ($record->filesByUse('access-image') as $f) {
                $res->attachments()->create(['role' => 'page', 'seq' => $f->seq, 'path' => $files[$f->href], 'sha256' => $f->sha256, 'mime' => $f->mime]);
            }
            return (string) $res->id;
        });
    }
}
