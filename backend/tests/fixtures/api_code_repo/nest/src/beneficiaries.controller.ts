import { Controller, Get, Post, Delete, Param, Body, UseGuards } from '@nestjs/common';
import { AuthGuard } from '@nestjs/passport';

@Controller('beneficiaries')
@UseGuards(AuthGuard('jwt'))
export class BeneficiariesController {
  @Get()
  findAll() { return []; }

  @Get(':id')
  findOne(@Param('id') id: string) { return {}; }

  @Post()
  create(@Body() dto: CreateDto) { return {}; }

  @Delete(':id')
  remove(@Param('id') id: string) { return {}; }
}
