-- Remove legacy non-executable example plugins (echo/clock/formatter and the
-- old runtime demo). The plugin management page now uses real marketplace
-- plugins backed by MCP runtimes.
DELETE FROM plugin_tools WHERE plugin_id IN (
  'example.echo', 'example.clock', 'example.formatter',
  'example.runtime.echo', 'example.echo.runtime'
);

-- tool_settings.tool_key has a foreign key to tools.tool_key, so remove the
-- agent bindings for these legacy tools first.
DELETE FROM tool_settings
WHERE tool_key IN (
  SELECT tool_key FROM tools
  WHERE source = 'plugin'
    AND (
      tool_key IN ('plugin.echo', 'plugin.clock', 'plugin.format')
      OR json_extract(spec_json, '$.pluginId') IN (
        'example.echo', 'example.clock', 'example.formatter',
        'example.runtime.echo', 'example.echo.runtime'
      )
    )
);

DELETE FROM tools
WHERE source = 'plugin'
  AND (
    tool_key IN ('plugin.echo', 'plugin.clock', 'plugin.format')
    OR json_extract(spec_json, '$.pluginId') IN (
      'example.echo', 'example.clock', 'example.formatter',
      'example.runtime.echo', 'example.echo.runtime'
    )
  );

DELETE FROM plugins WHERE plugin_id IN (
  'example.echo', 'example.clock', 'example.formatter',
  'example.runtime.echo', 'example.echo.runtime'
);

DELETE FROM plugin_signatures WHERE plugin_id IN (
  'example.echo', 'example.clock', 'example.formatter',
  'example.runtime.echo', 'example.echo.runtime'
);
