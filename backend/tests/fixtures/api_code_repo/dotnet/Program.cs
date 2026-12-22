var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();
var handler = new HttpClientHandler();
handler.ServerCertificateCustomValidationCallback = (m, c, ch, e) => true;
var admin = app.MapGroup("/admin").RequireAuthorization("AdminPolicy");
admin.MapGet("/users", () => Results.Ok());
app.MapGet("/health", () => "ok").AllowAnonymous();
app.MapPost("/webhooks/payment", (HttpRequest r) => Results.Ok());
app.Run();
