<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Contracts;

/**
 * The authors kept in eLibrary admin, offered to scan stations (pull-only: eLibrary admin is the master list).
 * Served as GET {prefix}/scan-import/authors?since=<ISO 8601>&page=<n> by the package's controller.
 *
 * Bind your own implementation in config('scan-import.authors.source') when the eLibrary's author model
 * is not a plain table (see docs/ElibraryMapper.example.php).
 */
interface AuthorSource
{
    /**
     * Authors changed after $since (null = all), oldest change first, one page.
     *
     * @return array{data: list<array{id: int|string, name: string, name_km?: ?string, name_latin?: ?string,
     *                                 variants?: list<string>, kind?: 'person'|'corporate'|'family', dates?: ?string,
     *                                 url?: ?string, updated_at: string, deleted?: bool}>, next_page: ?int}
     */
    public function page(?string $since, int $page, int $perPage): array;
}
