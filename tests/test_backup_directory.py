"""バックアップ領域のGit保護とWindows環境変数復元の回帰検証。"""
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from migration_tools import sheets_backup as backup


class BackupDirectoryTests(unittest.TestCase):
    # Gitを実行せず安全な戻り値を作る関数
    def results(self, ignored=0, tracked=b''):
        return [subprocess.CompletedProcess([],ignored,b'',b''),subprocess.CompletedProcess([],0,tracked,b'')]

    # 空文字も含めた現在の環境を両方のGitコマンドへ保持することを検証する関数
    def test_explicit_environment_preserves_empty_values(self):
        directory=backup.BACKUP_ROOT/'env_probe'
        with patch.dict(os.environ, {'BACKUP_TEST_EMPTY_VALUE':''}):
            expected=os.environ.copy()
            with patch.object(backup.subprocess,'run',side_effect=self.results()) as run:
                self.assertEqual(backup.protected_directory(directory),directory.resolve())
        self.assertEqual(run.call_count,2)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs['env'],expected)
            self.assertEqual(call.kwargs['env']['BACKUP_TEST_EMPTY_VALUE'],'')

    # 環境モック復元後も実際のGit読み取りが成功することを検証する関数
    def test_real_git_after_environment_patch_restore(self):
        with patch.dict(os.environ, {'BACKUP_TEST_ENV_PROBE':'1'}):
            pass
        directory=backup.BACKUP_ROOT/'env_probe'
        self.assertEqual(backup.protected_directory(directory),directory.resolve())

    # バックアップ領域外への書き込み先をGit実行前に拒否することを検証する関数
    def test_outside_backup_rejected_before_git(self):
        with patch.object(backup.subprocess,'run') as run:
            with self.assertRaises(ValueError):backup.protected_directory(backup.ROOT/'outside')
        run.assert_not_called()

    # 親ディレクトリへの脱出も正規化後に拒否することを検証する関数
    def test_parent_traversal_rejected(self):
        with patch.object(backup.subprocess,'run') as run:
            with self.assertRaises(ValueError):backup.protected_directory(backup.BACKUP_ROOT/'..'/'outside')
        run.assert_not_called()

    # Git除外されていない出力先を許可しないことを検証する関数
    def test_not_ignored_rejected(self):
        with patch.object(backup.subprocess,'run',side_effect=self.results(ignored=1)):
            with self.assertRaises(ValueError):backup.protected_directory(backup.BACKUP_ROOT/'probe')

    # 既に追跡されたバックアップがあれば保存を許可しないことを検証する関数
    def test_tracked_backups_rejected(self):
        with patch.object(backup.subprocess,'run',side_effect=self.results(tracked=b'local_backups/private.json\n')):
            with self.assertRaises(ValueError):backup.protected_directory(backup.BACKUP_ROOT/'probe')

    # Git障害を成功扱いせず標準エラーを保持することを検証する関数
    def test_git_failure_propagates_with_stderr(self):
        error=subprocess.CalledProcessError(128,['git','ls-files'],stderr=b'missing config value')
        with patch.object(backup.subprocess,'run',side_effect=[self.results()[0],error]):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                backup.protected_directory(backup.BACKUP_ROOT/'probe')
        self.assertIs(caught.exception,error)
        self.assertEqual(caught.exception.stderr,b'missing config value')


if __name__=='__main__':unittest.main()
