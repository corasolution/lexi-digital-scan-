<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

use Illuminate\Support\Facades\DB;
use Lexicore\ScanImport\Contracts\AuthorSource;

/**
 * Default AuthorSource: reads one table, column names from config('scan-import.authors.columns').
 * Soft-deleted rows (deleted_at) are sent as {deleted: true} so stations can mark them.
 */
final class TableAuthorSource implements AuthorSource
{
    public function page(?string $since, int $page, int $perPage): array
    {
        $cfg = (array) config('scan-import.authors');
        $c = (array) $cfg['columns'];
        $q = DB::table((string) $cfg['table']);
        if ($since !== null) {
            $q->where($c['updated_at'], '>', $since);
        }
        $rows = $q->orderBy($c['updated_at'])->orderBy($c['id'])
            ->offset(($page - 1) * $perPage)->limit($perPage + 1)->get();
        $more = $rows->count() > $perPage;
        $base = rtrim((string) ($cfg['public_url'] ?? ''), '/');
        $data = [];
        foreach ($rows->take($perPage) as $r) {
            $r = (array) $r;
            $variants = $c['variants'] && isset($r[$c['variants']]) ? json_decode((string) $r[$c['variants']], true) : [];
            $data[] = AuthorRow::normalise([
                'id' => $r[$c['id']],
                'name' => $r[$c['name']] ?? '',
                'name_km' => $c['name_km'] ? ($r[$c['name_km']] ?? null) : null,
                'name_latin' => $c['name_latin'] ? ($r[$c['name_latin']] ?? null) : null,
                'variants' => is_array($variants) ? $variants : [],
                'kind' => $c['kind'] ? ($r[$c['kind']] ?? 'person') : 'person',
                'dates' => $c['dates'] ? ($r[$c['dates']] ?? null) : null,
                'url' => $base !== '' ? $base . '/' . $r[$c['id']] : null,
                'updated_at' => (string) $r[$c['updated_at']],
                'deleted' => $c['deleted_at'] && !empty($r[$c['deleted_at']]),
            ]);
        }
        return ['data' => $data, 'next_page' => $more ? $page + 1 : null];
    }
}
