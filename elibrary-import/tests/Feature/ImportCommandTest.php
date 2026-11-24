<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Tests\Feature;

use Illuminate\Foundation\Testing\RefreshDatabase;
use Illuminate\Support\Facades\Storage;
use Lexicore\ScanImport\Laravel\ScanImportServiceProvider;
use Lexicore\ScanImport\Laravel\ScanRecord;
use Orchestra\Testbench\TestCase;

/**
 * Laravel integration (needs `composer install` with network). The framework-free core is
 * covered by tests/core.php, which runs without any dependencies.
 */
final class ImportCommandTest extends TestCase
{
    use RefreshDatabase;

    protected function getPackageProviders($app): array
    {
        return [ScanImportServiceProvider::class];
    }

    protected function defineEnvironment($app): void
    {
        $app['config']->set('database.default', 'testing');
        $app['config']->set('scan-import.disk', 'scans');
        $app['config']->set('filesystems.disks.scans', ['driver' => 'local', 'root' => sys_get_temp_dir() . '/scan-import-test']);
    }

    public function test_command_imports_package_into_staging_table(): void
    {
        $zip = __DIR__ . '/../fixtures/sample-batch.zip';
        $this->artisan('scan-import:run', ['package' => $zip])->assertSuccessful();
        $this->assertSame(2, ScanRecord::count());
        $book = ScanRecord::where('accession', 'LDS-2026-000001')->firstOrFail();
        $this->assertSame('ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក', $book->title);
        $this->assertStringContainsString('Article 12', $book->full_text);
        Storage::disk('scans')->assertExists('scans/LDS-2026-000001/access/LDS-2026-000001.pdf');

        $this->artisan('scan-import:run', ['package' => $zip])->assertSuccessful(); // idempotent
        $this->assertSame(2, ScanRecord::count());
    }

    public function test_http_push_queues_an_import(): void
    {
        config(['scan-import.http.enabled' => true, 'scan-import.http.middleware' => ['api']]);
        $this->refreshApplication(); // routes registered at boot
        $this->markTestIncomplete('Enable once the eLibrary auth guard for the desktop app is decided (sanctum token).');
    }
}
