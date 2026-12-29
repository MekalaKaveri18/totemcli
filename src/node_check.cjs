// Runs only inside TotemCLI's selected verifier. Collect the built-in
// runner's final summary instead of parsing terminal text or TAP printed
// by a project. Test code still shares this process with the framework.
(() => {
  const { readFileSync, writeSync } = require('node:fs');
  const { run } = require('node:test');
  const exit = process.exit.bind(process);
  const marker = readFileSync(0, 'utf8');
  if (!/^[a-f0-9]{32}$/.test(marker) || Number(process.versions.node.split('.')[0]) < 24) {
    writeSync(2, 'The isolated node:test runner requires Node.js 24 or newer.\n');
    exit(78);
  }
  let setup = false;
  let completed = false;
  let executed = 0;
  const entry = process.argv[1];
  const stream = run({ files: [entry], isolation: 'none', concurrency: 1 });
  stream.on('data', ({ type, data }) => {
    // With no registered tests Node emits a synthetic passing case named
    // after the file. Require a real case from the chosen test entry.
    if ((type === 'test:pass' || type === 'test:fail') && data.file === entry
        && data.name !== entry && data.details?.type === 'test' && !data.skip && !data.todo) {
      executed += 1;
    }
    if (type === 'test:fail' && !data.todo) {
      const error = data.details?.error;
      const cause = error?.cause ?? error;
      const code = cause?.code;
      if (['MODULE_NOT_FOUND', 'ERR_MODULE_NOT_FOUND', 'ERR_ACCESS_DENIED',
           'ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX', 'ERR_UNKNOWN_FILE_EXTENSION',
           'ERR_PACKAGE_PATH_NOT_EXPORTED', 'ERR_REQUIRE_ESM', 'EPERM'].includes(code)) {
        setup = true;
      }
      writeSync(2, (String(data.name) + ': ' + String(cause?.message ?? cause)).slice(0, 1200) + '\n');
    }
    if (type !== 'test:summary' || data.file !== undefined) return;
    if (completed) exit(78);
    completed = true;
    const { passed, failed, cancelled, tests } = data.counts;
    if (setup || !executed || !tests || !(passed || failed) || cancelled) {
      writeSync(2, setup ? 'Check the Node.js runtime and selected dependencies (--with PATH).\n'
                         : 'No runnable node:test cases or incomplete test suite.\n');
      exit(78);
    }
    const success = data.success && !failed;
    // Record the outcome only after all suites settle. EOF without a record
    // (including an early process.exit(0)) is never a successful check.
    writeSync(1, marker + ' ' + (success ? 'pass' : 'fail') + ' ' + passed + '\n');
    process.exitCode = success ? 0 : 1;
  });
})();
