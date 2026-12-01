# Check the existing Trivy YAML exception format without applying any exceptions here.
require 'date'
require 'yaml'

begin
  path = ARGV.fetch(0)
  # The upstream Trivy action splits ignore filenames on commas and shell whitespace.
  raise ArgumentError unless path.match?(%r{\A[.A-Za-z0-9_][A-Za-z0-9_./-]*\.ya?ml\z})
  raise ArgumentError if path.split('/').include?('..')
  raise ArgumentError unless File.realpath(path).start_with?(Dir.pwd + '/')
  document = YAML.safe_load(File.read(path), permitted_classes: [Date])
  raise ArgumentError unless document.is_a?(Hash) && (document.keys - %w[vulnerabilities misconfigurations secrets]).empty?

  %w[misconfigurations secrets].each do |section|
    raise ArgumentError unless document.fetch(section, []) == []
  end
  entries = document.fetch('vulnerabilities', [])
  raise ArgumentError unless entries.is_a?(Array)
  entries.each do |entry|
    raise ArgumentError unless entry.is_a?(Hash) && (entry.keys - %w[id paths statement expired_at]).empty?
    id, paths, statement, expiry = entry.values_at('id', 'paths', 'statement', 'expired_at')
    raise ArgumentError unless id.is_a?(String) && id.match?(/\A[A-Za-z0-9][A-Za-z0-9_.-]*\z/)
    raise ArgumentError unless paths.is_a?(Array) && !paths.empty? &&
                               paths.all? { |path| path.is_a?(String) && !path.strip.empty? && !path.match?(/[*?\[\]{}]/) }
    raise ArgumentError unless statement.is_a?(String) && !statement.strip.empty?
    raise ArgumentError unless expiry.to_s.match?(/\A\d{4}-\d{2}-\d{2}\z/)
    Date.iso8601(expiry.to_s) # Trivy applies the expiration when evaluating the exception.
  end
rescue Psych::Exception, ArgumentError, SystemCallError
  abort '::error::Image exceptions must use reviewed Trivy YAML with a specific vulnerability ID, literal paths, statement and expiration date.'
end
