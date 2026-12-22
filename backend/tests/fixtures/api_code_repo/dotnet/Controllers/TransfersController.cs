using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Authorization;

namespace Bank.Api.Controllers
{
    [ApiController]
    [Route("api/[controller]")]
    [Authorize]
    public class TransfersController : ControllerBase
    {
        private static readonly HttpClient client = new HttpClient();

        [HttpGet("{id:int}")]
        public async Task<IActionResult> Get([FromRoute] int id, [FromQuery] string currency)
        {
            var r = await client.GetAsync("https://swift-gateway.example-swift.net/status");
            return Ok();
        }

        [HttpPost]
        [AllowAnonymous]
        public IActionResult Create([FromBody] TransferDto dto) => Ok();
    }
}
