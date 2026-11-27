<?php

if ($argv[1] === 'cursor') {
    $db = new PDO('sqlite::memory:', options: [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
    $statement = $db->prepare('SELECT ? AS value UNION ALL SELECT 2');
    $statement->execute(['first']);
    $first = $statement->fetchColumn();
    try {
        $statement->execute([new stdClass()]);
        throw new LogicException('The unsupported parameter was accepted');
    } catch (Error $error) {
        $rejected = $error instanceof TypeError ? 'type_error' : 'conversion_error';
    }
    $next = $statement->fetchColumn();
    $statement->execute(['fresh']);
    echo json_encode(['first' => $first, 'rejected' => $rejected, 'after' => $next,
        'recovered' => $statement->fetchAll(PDO::FETCH_COLUMN)]), "\n";
    exit;
}

$db = new PDO('sqlite:' . $argv[2], options: [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$db->exec('CREATE TABLE jobs (id INTEGER PRIMARY KEY)');
if ($argv[3] === '1') {
    $db->exec('INSERT INTO jobs VALUES (1)');
}
$statement = $db->prepare('INSERT INTO jobs VALUES (?)');
$statuses = [];
foreach (array_slice($argv, 4) as $key) {
    try {
        if (!$statement->execute([(int) $key])) {
            throw new LogicException('Expected an exception for failures');
        }
        $statuses[] = 0;
    } catch (PDOException $error) {
        $statuses[] = $error->errorInfo[1] & 255;
    }
}
echo implode(',', $statuses), "\n";
