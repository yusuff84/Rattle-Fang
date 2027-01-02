using System.Net;

if (args.Length != 0)
{
    Console.Error.WriteLine("the benchmark fixture takes no arguments");
    return 1;
}

var timeout = TimeSpan.FromSeconds(5);
var builder = WebApplication.CreateBuilder();
// The default providers write a line for every request. The other fixtures keep no access log.
builder.Logging.ClearProviders();
builder.Services.Configure<HostOptions>(options => options.ShutdownTimeout = TimeSpan.FromSeconds(6));
builder.WebHost.UseSockets(options => options.Backlog = 4096); // Kestrel asks for 512.
builder.WebHost.ConfigureKestrel(options =>
{
    options.Listen(IPAddress.Loopback, 0);
    options.Limits.KeepAliveTimeout = timeout;
    options.Limits.RequestHeadersTimeout = timeout;
    options.Limits.MaxRequestHeadersTotalSize = 8192;
});

await using var app = builder.Build();
// A handler that returns a string gets a chunked response. These results send the fixed bytes with a Content-Length.
var plaintext = TypedResults.Text("Hello, World!"u8, "text/plain; charset=utf-8");
var json = TypedResults.Text("""{"message":"Hello, World!"}"""u8, "application/json");
app.MapGet("/plaintext", () => plaintext);
app.MapGet("/json", () => json);

await app.StartAsync();
Console.WriteLine($"READY {new Uri(app.Urls.Single()).Port}");
// The supervisor closes stdin after all clients disconnect. An asynchronous read of stdin would block a thread of the
// pool that serves the requests, so the wait has its own thread.
var stopped = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
new Thread(() =>
{
    using var input = Console.OpenStandardInput();
    input.ReadByte();
    stopped.SetResult();
}) { IsBackground = true }.Start();
await stopped.Task;
await app.StopAsync();
return 0;
