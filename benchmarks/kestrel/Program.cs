using System.Net;
using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;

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
var json = TypedResults.Text("""{"message":"Hello, World!"}"""u8, "application/json");
app.MapGet("/plaintext", () => "Hello, World!");
app.MapGet("/json", () => json);

await app.StartAsync();
var addresses = app.Services.GetRequiredService<IServer>().Features.GetRequiredFeature<IServerAddressesFeature>();
Console.WriteLine($"READY {new Uri(addresses.Addresses.Single()).Port}");
// The supervisor closes stdin after all clients disconnect.
await using var input = Console.OpenStandardInput();
await input.ReadAsync(new byte[1]);
await app.StopAsync();
return 0;
