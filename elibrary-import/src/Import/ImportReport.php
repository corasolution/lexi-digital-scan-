<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Import;

final class ImportReport implements \JsonSerializable
{
    /** @var list<array{accession:string,status:string,record_id:?string,error:?string}> */
    public array $items = [];

    public function __construct(public readonly string $batchId, public readonly bool $dryRun) {}

    public function add(string $accession, string $status, ?string $recordId, ?string $error = null): void
    {
        $this->items[] = ['accession' => $accession, 'status' => $status, 'record_id' => $recordId, 'error' => $error];
    }

    /** @return array<string,int> */
    public function counts(): array
    {
        $c = [];
        foreach ($this->items as $i) {
            $c[$i['status']] = ($c[$i['status']] ?? 0) + 1;
        }
        return $c;
    }

    public function hasFailures(): bool
    {
        return ($this->counts()['failed'] ?? 0) > 0;
    }

    public function jsonSerialize(): array
    {
        return ['batch_id' => $this->batchId, 'dry_run' => $this->dryRun, 'counts' => $this->counts(), 'items' => $this->items];
    }
}
