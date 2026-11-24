<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

/** Framework-free: one author as the station expects it (tests/core.php checks this). */
final class AuthorRow
{
    /** @param array<string,mixed> $a @return array<string,mixed> */
    public static function normalise(array $a): array
    {
        $kind = in_array($a['kind'] ?? 'person', ['person', 'corporate', 'family'], true) ? $a['kind'] : 'person';
        $name = trim((string) ($a['name'] ?? ''));
        $variants = array_values(array_unique(array_filter(array_map(fn ($v) => trim((string) $v), (array) ($a['variants'] ?? [])),
            fn ($v) => $v !== '' && $v !== $name)));
        return [
            'id' => $a['id'],
            'name' => $name,
            'name_km' => ($a['name_km'] ?? null) ?: null,
            'name_latin' => ($a['name_latin'] ?? null) ?: null,
            'variants' => $variants,
            'kind' => $kind,
            'dates' => ($a['dates'] ?? null) ?: null,
            'url' => ($a['url'] ?? null) ?: null,
            'updated_at' => (string) ($a['updated_at'] ?? ''),
            'deleted' => (bool) ($a['deleted'] ?? false),
        ];
    }
}
