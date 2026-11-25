
# Appended to local_app.server after ai_provider_server.py. The original upload handler accepts only
# .hwp/.hwpx/.txt; a .csv upload is passed on as "<name>.csv.txt", which local_app.service reads as CSV.
_HandlerBeforeCSV = Handler

class Handler(_HandlerBeforeCSV):
    def do_POST(self):
        parts = urlsplit(self.path)
        if parts.path == '/api/upload':
            from urllib.parse import parse_qsl, urlencode
            query = parse_qsl(parts.query, keep_blank_values=True)
            if any(k == 'filename' and v.lower().endswith('.csv') for k, v in query):
                query = [(k, v + '.txt' if k == 'filename' and v.lower().endswith('.csv') else v) for k, v in query]
                self.path = parts.path + '?' + urlencode(query)
        return super().do_POST()

original.Handler = Handler
