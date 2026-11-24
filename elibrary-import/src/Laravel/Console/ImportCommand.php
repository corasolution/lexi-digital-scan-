<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel\Console;

use Illuminate\Console\Command;
use Lexicore\ScanImport\Import\Importer;
use Lexicore\ScanImport\Laravel\Jobs\ImportScanBatch;

final class ImportCommand extends Command
{
    protected $signature = 'scan-import:run {package : Path to LDS-EXP-*.zip} {--dry-run : Verify and report without writing} {--queue : Run on the queue}';
    protected $description = 'Import a Lexi Digital Scan export package into the catalogue';

    public function handle(Importer $importer): int
    {
        $path = (string) $this->argument('package');
        if ($this->option('queue')) {
            $id = ImportScanBatch::queueFor(realpath($path) ?: $path, (bool) $this->option('dry-run'));
            $this->info("Queued as scan_import_batches #{$id}");
            return self::SUCCESS;
        }
        $report = $importer->import($path, (bool) $this->option('dry-run'));
        $this->table(['Accession', 'Status', 'Record', 'Error'], array_map(
            fn ($i) => [$i['accession'], $i['status'], $i['record_id'] ?? '', $i['error'] ?? ''], $report->items));
        $this->line(json_encode($report->counts()));
        return $report->hasFailures() ? self::FAILURE : self::SUCCESS;
    }
}
